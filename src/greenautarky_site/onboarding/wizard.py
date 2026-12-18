"""The first-boot onboarding wizard — page, step and completion views.

Onboarding views are unauthenticated (like stock HA onboarding) but gated
by the completion state — once onboarding is done, the endpoints return
403. The actual wizard HTML is built by the frontend build pipeline and
served as a static file by the component root (like onboarding.html).
Includes the admin bypass (``/admin``) and the QA reset endpoint.
"""

from __future__ import annotations

import asyncio
import base64
import importlib
import json
import logging
from datetime import UTC, datetime
from urllib.parse import urlencode

from aiohttp import web
from homeassistant.auth.const import GROUP_ID_USER
from homeassistant.auth.providers.homeassistant import InvalidAuth
from homeassistant.components import frontend
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .. import dashboards
from ..bypass_cookie import set_bypass_cookie
from ..consent import async_record_consent, get_outdated_consents
from ..console_as import ACCOUNT_MARKER_KEY, record_account
from ..const import (
    REQUIRED_FOR_COMPLETE,
    SITE_DEFAULT_LANGUAGE,
    SUB_USER_MIN_PASSWORD_LEN,
)
from ..household.dashboards_admin import _reconcile_dashboard_visibility
from ..household.masters import _read_master_user_ids, _write_master_users
from ..household.sub_users import _async_create_linked_person
from ..locale_defaults import async_apply_resident_locale_defaults
from ..redirects import redirect_keeping_query
from ..store import _async_get_hass_provider, _get_state, _get_store
from .messages import lang_of, msg
from .pin import _check_pin_verified, _pin_required
from .session import clear_sessions, session_valid, throttle

_LOGGER = logging.getLogger(__name__)


async def _async_account_state(hass: HomeAssistant, provider, username: str):
    """Where ``username`` stands, as ``(state, user, credentials)``.

    Asked BEFORE creating anything, and it has THREE answers, not two:

        absent    the provider does not know the name        -> create it
        linked    a user owns the credential                 -> adopt (password first)
        unlinked  the provider knows the name, nobody owns it -> heal (password first)

    ``unlinked`` is what a request dropped between ``async_add_auth`` and
    ``async_link_user`` leaves behind — a browser closed, a phone locked, a
    Wi-Fi hop while the step was running. Measured on a canary on 2026-09-24:
    this used to be answered as "no user", the create branch ran, the provider
    said ``username_already_exists``, the step answered 400 — and every retry
    with that address did the same. The resident could never finish onboarding
    with their own address.

    `async_get_or_create_credentials` would happily mint a credential object
    for a name the provider does not know, so existence is read from the
    provider's own user list first (see `_provider_has`).
    """
    if not await _provider_has(provider, username):
        return "absent", None, None
    creds = await provider.async_get_or_create_credentials({"username": username})
    user = await hass.auth.async_get_user_by_credentials(creds)
    return ("linked" if user is not None else "unlinked"), user, creds


async def _provider_has(provider, username: str) -> bool:
    """Does Home Assistant's own provider hold a credential for ``username``?

    Read from its user list, normalised exactly as the provider normalises, so
    two spellings of one address stay one account.

    NOT by calling the provider's login methods. The version this replaced
    called `provider.async_get_auth`, which HassAuthProvider does not have: the
    AttributeError was swallowed by a bare `except` and read as "the user
    exists", on every call, since the day it was written. And `validate_login`
    cannot answer either — it raises the same InvalidAuth for an unknown user
    and a wrong password, on purpose (timing safety).
    """
    if provider.data is None:
        await provider.async_initialize()
    wanted = provider.data.normalize_username(username)
    return any(
        provider.data.normalize_username(u["username"]) == wanted
        for u in provider.data.users
    )


async def _async_create_account(hass: HomeAssistant, provider, name: str,
                                username: str, password: str):
    """Create the user, its credential and the link between them — all or nothing.

    Run under ``asyncio.shield`` by the caller: a client that disconnects
    cancels the REQUEST, and a request cancelled between the credential and the
    link is exactly how the ``unlinked`` state above was reached. Shielded, the
    three steps finish together even when nobody is listening any more; the
    next attempt then finds a ``linked`` account and adopts it.

    If a step fails for a real reason, BOTH halves are undone — the user and the
    provider's credential. Undoing only the user is what left a name the
    provider refused to create again.
    """
    user = await hass.auth.async_create_user(name, group_ids=[GROUP_ID_USER])
    try:
        await provider.async_add_auth(username, password)
    except Exception:
        await _async_undo(hass, provider, user, None)
        raise
    try:
        credentials = await provider.async_get_or_create_credentials({"username": username})
        await hass.auth.async_link_user(user, credentials)
    except Exception:
        await _async_undo(hass, provider, user, username)
        raise
    return user, credentials


async def _async_orphan_named(hass: HomeAssistant, name: str):
    """A user called ``name`` that no credential can log into, or None.

    Only ever a leftover: no credential, not generated by the system, not the
    owner. Anyone who could sign in has at least one credential.
    """
    for u in await hass.auth.async_get_users():
        if u.name == name and not u.credentials and not u.system_generated and not u.is_owner:
            return u
    return None


async def _async_undo(hass: HomeAssistant, provider, user, username: str | None) -> None:
    """Best-effort removal of what `_async_create_account` managed to create."""
    if username is not None:
        try:
            await provider.async_remove_auth(username)
        except Exception:
            _LOGGER.exception("onboarding: could not remove the credential for %s", username)
    try:
        await hass.auth.async_remove_user(user)
    except Exception:
        _LOGGER.exception("onboarding: could not remove the half-created user %s", user.id)


def _mask_username(username: str) -> str:
    """``r***@example.invalid`` for ``resident@example.invalid``.

    Enough for the resident to recognise their own address, not enough to read
    it off the screen of a device they merely stand in front of.
    """
    local, at, domain = username.partition("@")
    return (local[:1] + "***" + at + domain) if local else "***"


async def _async_recorded_account_hint(hass: HomeAssistant, state: dict) -> str | None:
    """The masked address of the account THIS run already created, else None.

    "This run" is ``"account" in steps_done``: a reset clears that list, so the
    account a previous resident's run left behind (still in the marker list)
    does not count. The newest marked account is the one this run made. If it
    is gone or inactive the step may create one again.
    """
    if "account" not in state.get("steps_done", []):
        return None
    ids = state.get(ACCOUNT_MARKER_KEY)
    if not isinstance(ids, list) or not ids or not isinstance(ids[-1], str):
        return None
    user = await hass.auth.async_get_user(ids[-1])
    if user is None or not user.is_active or user.system_generated:
        return None
    for cred in user.credentials:
        if cred.auth_provider_type == "homeassistant":
            return _mask_username(str(cred.data.get("username", "")))
    return None


#: The user id THIS run's account step created itself (never an adopted one).
#: Replacement deletes this id and no other; a reset clears it.
RUN_ACCOUNT_KEY = "onboarding_run_account_id"


async def _async_replaceable_run_account(hass: HomeAssistant, state: dict, request: web.Request):
    """The user a PIN-verified resident may replace, else None.

    Replacement (Odoo #1695, decided 2026-11-09): before ``complete`` no data
    hangs on the account, and the PIN proves physical access, so a resident who
    verified the PIN in THIS run may swap the not-yet-completed account for a
    new one. Every condition below is a hard stop, because the action deletes a
    user:

    * the run is PIN-verified and the device HAS a PIN (``_pin_required``): on a
      device without one nobody can have proven anything, so nothing is
      replaceable there (the gate refuses such a device anyway);
    * not completed, and ``account`` is in ``steps_done`` (this run made one);
    * the id is the one this run's account step CREATED and recorded
      (:data:`RUN_ACCOUNT_KEY`) and is also in the account marker list - an
      adopted account, or any id the wizard did not create, is never deleted;
    * the user still exists, is active, and is not an owner, admin or system
      user.
    """
    if state.get("completed") or not session_valid(hass, request):
        return None
    if not _pin_required(hass):
        return None
    if "account" not in state.get("steps_done", []):
        return None
    uid = state.get(RUN_ACCOUNT_KEY)
    marked = state.get(ACCOUNT_MARKER_KEY)
    if not isinstance(uid, str) or not isinstance(marked, list) or uid not in marked:
        return None
    user = await hass.auth.async_get_user(uid)
    if user is None or not user.is_active or user.system_generated:
        return None
    if user.is_owner or user.is_admin:
        return None
    return user


async def _async_delete_run_account(hass: HomeAssistant, provider, state: dict, user) -> None:
    """Delete the run's account and everything the account step attached to it.

    The user, its login credential(s), its Person, its personal dashboard, a
    main-user flag it holds, and its bookkeeping. ``account`` leaves
    ``steps_done`` so a failure while creating the replacement can never leave
    a wizard that looks set up and has nobody who can log in (the guard on
    ``complete`` then refuses, and the step can simply be retried).
    """
    from ..household.sub_users import _async_delete_linked_person

    for cred in list(user.credentials):
        if cred.auth_provider_type == "homeassistant":
            try:
                await provider.async_remove_auth(str(cred.data.get("username", "")))
            except Exception:
                _LOGGER.exception("onboarding: could not remove the credential of the replaced account")
    await _async_delete_linked_person(hass, user.id)
    await dashboards.async_delete_personal_dashboard(hass, state, user.id)
    try:
        masters = await hass.async_add_executor_job(_read_master_user_ids, hass)
        if user.id in masters:
            await hass.async_add_executor_job(_write_master_users, hass, masters - {user.id})
    except Exception as err:
        _LOGGER.warning("onboarding: could not clear the main-user flag of the replaced account: %s", err)
    await hass.auth.async_remove_user(user)

    marked = state.get(ACCOUNT_MARKER_KEY)
    if isinstance(marked, list) and user.id in marked:
        marked.remove(user.id)
    state.pop(RUN_ACCOUNT_KEY, None)
    state["steps_done"] = [s for s in state.get("steps_done", []) if s != "account"]
    await _get_store(hass).async_save(state)
    _LOGGER.warning("onboarding: the not-yet-completed account of this run was replaced on request")


def _check_account_exists(hass: HomeAssistant) -> web.Response | None:
    """Return a 409 if no resident account has been created yet.

    ``complete`` is a one-way door: it sets ``completed: true``, and every
    other wizard step is then refused by :func:`_check_not_completed` — most
    importantly ``create_user``. So a flow that reaches ``complete`` without an
    account leaves a device that counts as onboarded and has nobody who can log
    in, and the only ways back are an admin token or a reflash.

    That is not hypothetical: on 2026-09-22 a ``create_user`` call was rejected
    for a missing ``client_id``, the flow carried on to ``complete``, and the
    device ended the wizard with one admin (created by converge) and no
    resident. The PIN gate added in 2.9.1 does not catch this — the caller had
    the PIN. The missing guard is ORDER, not authentication.

    The subject is the STATE the account step records, not a user count: a
    device always has the converge-created admin, so counting users would pass
    on exactly the broken device.
    """
    state = _get_state(hass)
    if "account" not in state.get("steps_done", []):
        return web.json_response(
            {
                "message": (
                    "No resident account on this device yet — complete the "
                    "account step first. Finishing here would close the wizard "
                    "with nobody able to log in."
                )
            },
            status=409,
        )
    return None


def _check_required_consents(hass: HomeAssistant) -> web.Response | None:
    """Return a 409 if a consent required for ``complete`` is not recorded.

    Odoo #1004 (F-A): ``complete`` used to persist ``completed: true`` with
    ``consents: {}``, so a device could finish onboarding with no GDPR
    acceptance on record. The subject is the versioned ``consents`` record,
    which is what ``/consent/status`` reports; the legacy ``gdpr_accepted``
    boolean and the ``steps_done`` marker prove only that a page was visited.
    A stale version counts as missing, same as ``/consent/status``.
    """
    outdated = get_outdated_consents(_get_state(hass))
    missing = [c for c in REQUIRED_FOR_COMPLETE if c in outdated]
    if missing:
        return web.json_response(
            {
                "code": "consent_missing",
                "missing": missing,
                "message": (
                    "Required consent not recorded: "
                    + ", ".join(missing)
                    + ". Accept the privacy policy (GDPR) before finishing "
                    "the setup."
                ),
            },
            status=409,
        )
    return None


def _check_not_completed(hass: HomeAssistant) -> web.Response | None:
    """Return a 403 response if onboarding is already completed."""
    state = _get_state(hass)
    if state.get("completed"):
        return web.json_response(
            {"code": "already_completed", "message": "Onboarding already completed"},
            status=403
        )
    return None


class GAOnboardingPageView(HomeAssistantView):
    """Redirect to the built greenautarky-setup.html page.

    The actual HTML is built by the frontend build pipeline and served as a
    static file by the frontend component (just like onboarding.html).
    """

    url = "/greenautarky-setup"
    name = "greenautarky_site:page"
    requires_auth = False

    async def get(self, request: web.Request) -> web.Response:
        """Redirect to the built frontend page."""
        hass: HomeAssistant = request.app["hass"]
        state = _get_state(hass)
        # Both targets keep the caller's query: the device label's QR code
        # carries ?pin=&device=, and this route is one of the two the sweep of
        # 2026-09-22 found still dropping it (see redirects.py).
        if state.get("completed"):
            raise redirect_keeping_query(request, "/", drop=("pin",))
        raise redirect_keeping_query(request, "/greenautarky-setup.html", drop=("pin",))


class GAAdminBypassView(HomeAssistantView):
    """Admin shortcut that bypasses the GA tenant onboarding wizard.

    GET /admin redirects to /auth/authorize with self-referential OAuth
    params and ga_bypass=1, landing the admin on the normal HA login page
    (not the tenant onboarding wizard) regardless of onboarding state.

    Self-referential OAuth params (client_id = device origin, redirect_uri =
    device-origin/config) are required because <ha-authorize> rejects the
    request as "Invalid redirect URI" otherwise. /config is used instead
    of /lovelace so a logged-in admin lands in HA Settings — never on the
    GA setup panel which is the auto-default while onboarding is incomplete.

    A `ga_bypass=1` cookie is also set on the redirect response so the
    server-side IndexView patch (`_patch_index_view_for_wizard_redirect` in
    __init__.py) skips its wizard redirect when the post-OAuth
    `/config?code=…` landing arrives without the `ga_bypass=1` query (HA's
    OAuth strips query params from redirect_uri). The cookie only lifts the
    redirect (and flips `completed` in the status view); HA authentication is
    still required for everything beyond the frontend shell.
    """

    url = "/admin"
    name = "greenautarky_site:admin"
    requires_auth = False

    async def get(self, request: web.Request) -> web.Response:
        """Redirect to /auth/authorize with admin-bypass params."""
        # Build origin from the request so it works regardless of how the
        # device is reached (NetBird IP, LAN IP, hostname, public domain).
        origin = f"{request.scheme}://{request.host}"
        # `auth_callback=1` is required so the HA frontend SPA recognises
        # `/config?code=…&auth_callback=1` as its own OAuth callback and
        # exchanges the code for a token. Without it the SPA discards the
        # code and starts a fresh OAuth round-trip, forcing a second login.
        #
        # `state` mirrors what home-assistant-js-websocket does on its own
        # OAuth init: base64(JSON({hassUrl, clientId})). Without it the SPA
        # crashes with "InvalidCharacterError: atob" while validating the
        # callback. Bytes-form base64 to match what HA produces (no padding
        # is fine — HA decodes via atob which is permissive).
        state = base64.b64encode(
            json.dumps({"hassUrl": origin, "clientId": f"{origin}/"}).encode()
        ).decode()
        params = urlencode(
            {
                "client_id": f"{origin}/",
                "redirect_uri": f"{origin}/config?auth_callback=1",
                "state": state,
                "ga_bypass": "1",
            }
        )
        response = web.Response(
            status=302,
            headers={"location": f"/auth/authorize?{params}"},
        )
        set_bypass_cookie(response)
        return response


#: The ONLY persisted-state keys the anonymous status view may return. Pinned
#: by tests/test_login_flow_2_12_13.py::test_status_returns_only_the_allow_listed_fields. Derived from the wizard bundle's reads
#: (`pin_required`, `pin_verified`) and ga-onboarding-redirect.js (`completed`);
#: `tenant_mode`, `gdpr_accepted`, `steps_done` are read by fleet tooling
#: (e2e WIZ-03, ga-onboarding.py).
STATUS_FIELDS = ("completed", "tenant_mode", "gdpr_accepted", "steps_done")


class GAOnboardingStatusView(HomeAssistantView):
    """Return current onboarding status."""

    url = "/api/greenautarky_site/status"
    name = "api:greenautarky_site:status"
    requires_auth = False

    async def get(self, request: web.Request) -> web.Response:
        """Return onboarding status including PIN verification state."""
        hass: HomeAssistant = request.app["hass"]
        state = _get_state(hass)
        # ALLOW-LIST, never `{**state}` (F4, 2.12.13): the persisted state also
        # holds invite hashes, user ids, consent timestamps and lockout timers,
        # and this view is anonymous. Only what the wizard and the redirect
        # script read leaves the device.
        response = {k: state[k] for k in STATUS_FIELDS if k in state}

        # Admin bypass cookie: report completed=true so authorize.ts (client-side)
        # skips the GA onboarding redirect and shows the normal HA login.
        if request.cookies.get("ga_bypass") == "1":
            response["completed"] = True

        # Add PIN status fields
        # The PIN step is always required: a device without a PIN file is not
        # provisioned, and the gate refuses it (fail closed, 2.12.8). Reporting
        # pin_required=False there made the wizard skip the PIN page and hit the
        # refusal one step later with nothing to enter.
        response["pin_required"] = True
        response["pin_provisioned"] = _pin_required(hass)
        # Per browser session, not per device (F2): "someone verified" is not
        # something to tell an anonymous caller.
        response["pin_verified"] = session_valid(hass, request)

        return self.json(response)


#: A consent page with fewer rendered characters than this is blank or broken
#: (the shortest real one, the privacy page, is ~800; the telemetry page ~2200).
MIN_CONSENT_TEXT_CHARS = 200
TEXT_SHOWN_HEADER = "X-GA-Text-Shown"


def _check_consent_text_shown(request: web.Request, what: str) -> web.Response | None:
    """Refuse a consent POST from a page that says it showed no text (Odoo #2287).

    The setup page's guard sends ``X-GA-Text-Shown: <characters rendered>`` with
    the privacy POST (and with ``/telemetry``, which the compiled wizard does NOT
    use: it stores the telemetry decision over the websocket, where this check
    cannot run - there the guard's inert page is the protection). The header is a
    CLAIM OF THE PAGE: protection against a blank page in a normal browser, not
    proof of consent - any client can send any number. A versioned text hash is a
    later step (Odoo #2287 follow-up). Present and too small: refuse
    with 409 and record nothing. ABSENT: a page cached from before this version
    cannot send it, and must not break an onboarding that is already running -
    accepted, and logged so the gap is visible.
    """
    raw = (getattr(request, "headers", None) or {}).get(TEXT_SHOWN_HEADER)
    if raw is None:
        _LOGGER.warning(
            "onboarding: %s consent without %s - an older setup page; accepted", what, TEXT_SHOWN_HEADER
        )
        return None
    try:
        shown = int(str(raw).strip())
    except ValueError:
        shown = -1
    if shown >= MIN_CONSENT_TEXT_CHARS:
        return None
    _LOGGER.warning("onboarding: %s consent refused - the page showed %s characters of text", what, raw)
    lang = lang_of((getattr(request, "headers", None) or {}).get("Accept-Language", ""))
    return web.json_response(
        {"code": "consent_text_not_shown", "message": msg("text_not_shown", lang)}, status=409
    )


class GAOnboardingGDPRView(HomeAssistantView):
    """Handle GDPR consent."""

    url = "/api/greenautarky_site/gdpr"
    name = "api:greenautarky_site:gdpr"
    requires_auth = False

    async def post(self, request: web.Request) -> web.Response:
        """Accept GDPR consent."""
        hass: HomeAssistant = request.app["hass"]
        if err := _check_not_completed(hass):
            return err
        if err := _check_pin_verified(hass, request):
            return err

        state = _get_state(hass)
        store = _get_store(hass)

        body = await request.json()
        if not body.get("accepted", False):
            # A "no" is not an acceptance: record nothing and do not mark the
            # step done (Odoo #1004), or `complete` would be one call away.
            state["gdpr_accepted"] = False
            await store.async_save(state)
            return web.json_response(
                {
                    "code": "consent_declined",
                    "message": "The privacy policy must be accepted to continue.",
                },
                status=400,
            )
        if err := _check_consent_text_shown(request, "gdpr"):
            return err
        state["gdpr_accepted"] = True
        # Write the versioned record the gate on `complete` reads; the legacy
        # boolean alone left the two sources of truth apart (Odoo #1004, F-B).
        await async_record_consent(hass, store, state, "gdpr")
        if "gdpr" not in state["steps_done"]:
            state["steps_done"].append("gdpr")
        await store.async_save(state)

        return self.json({"status": "ok"})


class GALedConfigView(HomeAssistantView):
    """Read/set the iHost status-LED on/off preference.

    The status LED is driven at runtime by ga_manager (Yellow=starting,
    Green=connected, Breathing Red=error). A customer can turn it off;
    this view persists ``led_disabled`` into the onboarding HA Store and
    ga_manager reads it from
    ``/homeassistant/.storage/greenautarky_site`` to decide whether
    to drive the ring or set it Off.

    Settable any time post-install (no onboarding-completion guard), so
    no ``_check_not_completed`` / ``_check_pin_verified`` gating here.
    """

    url = "/api/greenautarky_site/led"
    name = "api:greenautarky_site:led"
    requires_auth = False

    async def get(self, request: web.Request) -> web.Response:
        """Return the current LED on/off preference."""
        hass: HomeAssistant = request.app["hass"]
        state = _get_state(hass)
        return self.json({"led_disabled": bool(state.get("led_disabled", False))})

    async def post(self, request: web.Request) -> web.Response:
        """Set the LED on/off preference."""
        hass: HomeAssistant = request.app["hass"]
        state = _get_state(hass)
        store = _get_store(hass)

        body = await request.json()
        state["led_disabled"] = bool(body.get("led_disabled", False))
        state["led_modified"] = datetime.now(UTC).isoformat()
        state["led_modified_by"] = "gaci"
        await store.async_save(state)

        return self.json({"status": "ok", "led_disabled": state["led_disabled"]})


def _telemetry_set_preferences():
    """The telemetry component's consent entry point, or None if it is older.

    Resolved at call time, not import time: the two components load in no fixed
    order, and on a device the module lives under ``custom_components``.
    """
    for name in ("custom_components.greenautarky_telemetry", "greenautarky_telemetry"):
        try:
            module = importlib.import_module(name)
        except ImportError:
            continue
        setter = getattr(module, "async_set_preferences", None)
        if setter is not None:
            return setter
    return None


def _telemetry_clear_preferences():
    """The telemetry component's "forget the decision" entry point, or None.

    Resolved at call time for the same reason as the setter above.
    """
    for name in ("custom_components.greenautarky_telemetry", "greenautarky_telemetry"):
        try:
            module = importlib.import_module(name)
        except ImportError:
            continue
        clear = getattr(module, "async_clear_preferences", None)
        if clear is not None:
            return clear
    return None


async def _async_reset_telemetry_preferences(hass: HomeAssistant) -> str:
    """Forget the previous resident's telemetry decision.

    Returns ``"absent"`` (no telemetry component on this device, nothing to
    reset) or ``"cleared"``: the component removes its stored record, so the OS
    gate finds none and sends neither tier, as on a freshly flashed device, and
    the wizard's telemetry page starts from its defaults.

    It does NOT record the starting values instead: the component's setter
    records a decision (``accepted_at``, policy version), and a reset that used
    it left a decision on record that nobody had made. A component without the
    clear entry point raises :class:`TelemetryTooOld` WITHOUT changing anything.
    """
    telemetry_data = hass.data.get("greenautarky_telemetry")
    if not telemetry_data:
        return "absent"
    clear = _telemetry_clear_preferences()
    if clear is None:
        raise TelemetryTooOld
    await clear(hass)
    return "cleared"


class TelemetryTooOld(Exception):
    """greenautarky_telemetry cannot forget a decision (no ``async_clear_preferences``)."""


class GAOnboardingTelemetryView(HomeAssistantView):
    """Handle telemetry preferences."""

    url = "/api/greenautarky_site/telemetry"
    name = "api:greenautarky_site:telemetry"
    requires_auth = False

    async def post(self, request: web.Request) -> web.Response:
        """Save telemetry preferences."""
        hass: HomeAssistant = request.app["hass"]
        if err := _check_not_completed(hass):
            return err
        if err := _check_pin_verified(hass, request):
            return err

        state = _get_state(hass)
        store = _get_store(hass)

        body = await request.json()
        if err := _check_consent_text_shown(request, "telemetry"):
            return err

        # Forward to greenautarky_telemetry — as a DECISION, through its entry
        # point. This used to write `error_logs` / `metrics` as flat keys into
        # the component's preferences dict and save that. A v2 record keeps
        # the truth in `tiers.<tier>.value`, which the flat write never
        # touched, and the OS gate reads the tiers: a resident who said yes to
        # Tier 2 was stored as `tier2: false` (bench device, 2026-09-16; Tier 1
        # looked right only because its default is True).
        telemetry_data = hass.data.get("greenautarky_telemetry")
        if telemetry_data:
            error_logs = bool(body.get("error_logs", False))
            metrics = bool(body.get("metrics", False))
            setter = _telemetry_set_preferences()
            if setter is not None:
                await setter(hass, error_logs=error_logs, metrics=metrics)
            else:
                # Older telemetry component (< 0.2.4). Keep the legacy write so
                # the wizard finishes — and say what it cannot record. A silent
                # fallback here is the same defect under another name.
                _LOGGER.warning(
                    "telemetry step: greenautarky_telemetry has no "
                    "async_set_preferences (component older than 0.2.4) — writing "
                    "the legacy flat keys only; the tier record stays at its defaults"
                )
                prefs = telemetry_data["preferences"]
                prefs["error_logs"] = error_logs
                prefs["metrics"] = metrics
                telemetry_store: Store = telemetry_data["store"]
                await telemetry_store.async_save(prefs)

        if "telemetry" not in state["steps_done"]:
            state["steps_done"].append("telemetry")
        await store.async_save(state)

        return self.json({"status": "ok"})


class GAOnboardingEthernetView(HomeAssistantView):
    """Retired wizard step (Odoo #2262): answers 200 and does nothing.

    Owner decision 2026-12-04/08: Ethernet is OFF after provisioning and only
    the fleet-manager switches it on, per device (ga_manager option
    ``ethernet.force_enabled``). The wizard no longer asks, records no consent
    and never touches the NIC. Until 2.16 this view ran ``ga-manage-ethernet``,
    which does not exist in the Core container, so with the toggle ON (its
    default) the resident got HTTP 500 (BOSv1.6.2-rc2 gate F6).

    Kept, with the PIN and not-completed gates, so that an already-open page
    from an older bundle gets a clean answer instead of 404/500. A stored
    ``consents.ethernet`` from earlier runs is left untouched.
    """

    url = "/api/greenautarky_site/ethernet"
    name = "api:greenautarky_site:ethernet"
    requires_auth = False

    async def post(self, request: web.Request) -> web.Response:
        """Acknowledge and ignore."""
        hass: HomeAssistant = request.app["hass"]
        if err := _check_not_completed(hass):
            return err
        if err := _check_pin_verified(hass, request):
            return err
        return self.json({"status": "ok", "ethernet": "managed_by_fleet_manager"})


_WIZARD_LOCK_KEY = "greenautarky_site_wizard_lock"


#: A locked step that has not finished after this long is abandoned: a hung store
#: or auth call must not hold the lock (and so every later step) forever.
WIZARD_STEP_TIMEOUT_S = 60


def _timed_out(request: web.Request) -> web.Response:
    from .messages import lang_of, msg

    hdr = getattr(request, "headers", None) or {}
    lang = lang_of(hdr.get("X-GA-Lang") or hdr.get("Accept-Language", ""))
    _LOGGER.error("onboarding: a wizard step did not finish within %s s - abandoned", WIZARD_STEP_TIMEOUT_S)
    return web.json_response(
        {"code": "step_timeout", "message": msg("step_timeout", lang)}, status=503
    )


def _wizard_lock(hass: HomeAssistant) -> asyncio.Lock:
    """ONE lock for the steps that decide who the resident is (Odoo #2287).

    ``complete``, ``create_user`` and the replacement inside it must not
    interleave: a ``complete`` that lands while a replacement is awaiting its
    deletes used to hand out a new account and an auth_code AFTER completion,
    and two taps on "replace" raced into a KeyError. The gates are checked
    again once the lock is held (they run inside the locked body).
    """
    return hass.data.setdefault(_WIZARD_LOCK_KEY, asyncio.Lock())


class GAOnboardingCompleteView(HomeAssistantView):
    """Mark onboarding as complete."""

    url = "/api/greenautarky_site/complete"
    name = "api:greenautarky_site:complete"
    requires_auth = False

    async def post(self, request: web.Request) -> web.Response:
        """Complete the GA onboarding."""
        try:
            async with _wizard_lock(request.app["hass"]), asyncio.timeout(WIZARD_STEP_TIMEOUT_S):
                return await self._post_locked(request)
        except TimeoutError:
            return _timed_out(request)

    async def _post_locked(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if err := _check_not_completed(hass):
            return err
        # Behind the PIN like the account step, and for the same reason. Until
        # 2.9.1 this step took an empty, unauthenticated POST and set
        # ``completed: true`` — the wizard vanished from a device that had no
        # resident account yet, and only an admin token could bring it back
        # (measured on a bench device, 2026-09-16). Telemetry got
        # the same gate: it records consents, and a consent nobody proved
        # physical access for is not one.
        if err := _check_pin_verified(hass, request):
            return err
        # The PIN says someone stood at the device. It does not say the wizard
        # was walked. See _check_account_exists.
        if err := _check_account_exists(hass):
            return err
        # And the consent: ``completed`` is also the claim that the resident
        # accepted the privacy policy. See _check_required_consents.
        if err := _check_required_consents(hass):
            return err

        state = _get_state(hass)
        store = _get_store(hass)

        added = "complete" not in state["steps_done"]
        if added:
            state["steps_done"].append("complete")
        state["completed"] = True
        try:
            await store.async_save(state)
        except BaseException:
            # A save that failed or was abandoned (timeout) must not leave a
            # device that is "completed" in memory and not on disk.
            state["completed"] = False
            if added and "complete" in state["steps_done"]:
                state["steps_done"].remove("complete")
            raise

        # Remove the sidebar panel (for app users)
        frontend.async_remove_panel(
            hass, "greenautarky-setup-panel", warn_if_unknown=False
        )

        _LOGGER.info("greenautarky onboarding completed")

        return self.json({"status": "ok", "redirect": "/"})


class GAOnboardingCreateUserView(HomeAssistantView):
    """Create a user account during greenautarky onboarding.

    This endpoint is unauthenticated (the end user has no account yet).
    It creates a normal (non-admin) user and returns an auth_code so the
    frontend can authenticate and continue with authenticated steps.
    """

    url = "/api/greenautarky_site/create_user"
    name = "api:greenautarky_site:create_user"
    requires_auth = False

    async def post(self, request: web.Request) -> web.Response:
        """Create a new user and return auth_code for frontend auth."""
        try:
            async with _wizard_lock(request.app["hass"]), asyncio.timeout(WIZARD_STEP_TIMEOUT_S):
                return await self._post_locked(request)
        except TimeoutError:
            return _timed_out(request)

    async def _post_locked(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        if err := _check_not_completed(hass):
            return err
        if err := _check_pin_verified(hass, request):
            return err

        body = await request.json()
        client_id = body.get("client_id", "").strip()
        name = body.get("name", "").strip()
        # Home Assistant's auth provider normalises a username with
        # `username.strip().casefold()` and REFUSES a credential whose username
        # is not already in that form (`InvalidUsername:
        # username_not_normalized`). `.strip()` alone covers the whitespace half
        # and not the case half, so every address carrying a capital letter —
        # the normal way a person writes their own e-mail — ended this step with
        # a generic "could not create the credential" and no hint about what to
        # change (#53, measured on a bench device 2026-09-15).
        #
        # The same normalisation is applied HERE so that what we store, what the
        # resident later types, and what the provider accepts are one spelling.
        # Deliberately only the USERNAME: `name` is a person's name, not an
        # identifier, and keeps its capitals.
        username = body.get("username", "").strip().casefold()
        password = body.get("password", "")
        # This used to read `language` and drop it on the floor, so every
        # device kept running on HA's built-in "en" no matter what the wizard
        # sent. Server-side translations follow this field — that is how a
        # reset device ended up seeding rooms called "Living Room" (KB #169).
        # German is the product default; an explicit choice still wins.
        language = (body.get("language") or SITE_DEFAULT_LANGUAGE).strip()
        lang = lang_of(language)

        if not name or not username or not password or not client_id:
            return self.json_message(msg("fields_required", lang), status_code=400)

        # Create user in normal user group (not admin)
        provider = _async_get_hass_provider(hass)
        await provider.async_initialize()

        # THE ACCOUNT STEP IS NOT A DEAD END, AND IT DOES NOT LEAK USERS.
        #
        # This used to create the HA user FIRST and then add the credential. A
        # username that already existed raised InvalidUser, the handler
        # returned 400 — and the user it had just created stayed behind,
        # credential-less and invisible to the wizard. The panel offers no way
        # past this step, so the resident could only press the button again,
        # and every press left another orphan.
        #
        # Measured on a bench device 2026-08-27: FIVE attempts, THIRTEEN users
        # named "resident", exactly one of them able to log in. The device sat
        # at completed:false with "account" already in steps_done — set up, and
        # locked out. A dropped connection while submitting is enough to reach
        # that state.
        #
        # So: ask before creating, and if the credential already belongs to
        # someone, ADOPT that user instead of failing. Onboarding is a flow a
        # person walks once; it has to survive being walked twice.
        created_here = False
        state, existing_user, credentials = await _async_account_state(hass, provider, username)
        # PASSWORD RULE on the primary path (Odoo #2052, EN 18031). The sub-user
        # join has enforced a minimum since it was written; the main account,
        # the one that matters most, accepted any non-empty string, including
        # one space. Counted on the TRIMMED value so padding cannot satisfy it;
        # the password itself is stored exactly as typed, because trimming what
        # is stored would lock out a resident whose password has an edge space.
        #
        # Only where a credential is about to be CREATED (state "absent"), and
        # BEFORE the replace branch deletes the old account: refusing after
        # that would leave the device with no account. Adopting an existing
        # account is a login, not a new password, so a legacy short one still
        # gets through a retried step (the "not a dead end" rule above).
        if state == "absent" and len(password.strip()) < SUB_USER_MIN_PASSWORD_LEN:
            return self.json_message(
                f"password too short (min {SUB_USER_MIN_PASSWORD_LEN})",
                status_code=400,
            )
        if state == "absent":
            # A SECOND ADDRESS FOR THE SAME RUN. This run already created its
            # account (a page reload during the consent recovery of Odoo #1695
            # restarts the wizard at the account step with `account` in
            # steps_done and `pin_verified` kept). A different address here
            # used to mint a second HA user and a second Person next to the
            # first, and the console login's "as resident" then refuses on two
            # marked accounts. Refuse with a code the page handles; the same
            # address (+ password) is adopted below, as before.
            hint = await _async_recorded_account_hint(hass, _get_state(hass))
            if hint is not None:
                run_state = _get_state(hass)
                replaceable = await _async_replaceable_run_account(hass, run_state, request)
                if body.get("replace_account") is True and replaceable is not None:
                    if err := throttle(hass, "replace", limit=10, window_s=600, lang=lang):
                        return err
                    # Explicit request from a PIN-verified run (see
                    # _async_replaceable_run_account): the old account goes.
                    await _async_delete_run_account(hass, provider, run_state, replaceable)
                    if err := _check_not_completed(hass):  # belt and braces next to the lock
                        return err
                    hint = None
            if hint is not None:
                _LOGGER.warning(
                    "onboarding: an account was already created in this run (%s); "
                    "refusing a second one for another address", hint,
                )
                return web.json_response(
                    {
                        "code": "account_exists",
                        "hint": hint,
                        # The page offers "replace" only when this is true.
                        "replaceable": replaceable is not None,
                        "message": msg("account_exists_other", lang, hint=hint),
                    },
                    status=409,
                )
        if state != "absent":
            # Guessing protection against someone WITHOUT this run's proof: 5
            # tries / 10 min. The resident who proved the PIN in this run and
            # is typing the address of the account THIS run created is exempt
            # (Odoo #2287): locking them out for ten minutes after a few tries
            # on a flaky page was a dead end, and that account is theirs to
            # replace anyway. Everyone else - no PIN proof, an account the run
            # did not create, a completed onboarding - keeps the limit.
            run_acct = (
                await _async_replaceable_run_account(hass, _get_state(hass), request)
                if existing_user is not None
                else None
            )
            own_run_account = run_acct is not None and run_acct.id == existing_user.id
            if not own_run_account:
                if err := throttle(hass, "adopt", limit=5, window_s=600, lang=lang):
                    return err
            # Adopting an account — or healing a half-created one — means handing
            # out an auth_code for it, so the password has to be checked FIRST.
            # Without this, everyone who gets past the physical PIN could sign in
            # as an already-onboarded resident by typing their address — the
            # retry fix would have traded a dead end for a way in. The legitimate
            # case is someone re-submitting the form they just filled, so they
            # have the password; a mismatch is a wrong password...
            try:
                await provider.async_validate_login(username, password)
            except InvalidAuth:
                _LOGGER.warning(
                    "onboarding: %s already exists (%s) and the password did not "
                    "match — refusing to adopt the account",
                    username, state,
                )
                # ...and it must not be a dead end (Odoo #2287). The SAME address
                # with another password is, in practice, a resident who started
                # the wizard again after the first password was lost to a dropped
                # page. If that address is THE account this very run created and
                # this browser proved the PIN, the resident may replace it - the
                # same rule, and the same guard, as a different address
                # (_async_replaceable_run_account). Anything else - completed,
                # no PIN proof from this browser, an account this run did not
                # create - stays a plain 401: this is never a way to take over
                # an existing resident's account.
                run_state = _get_state(hass)
                replaceable = (
                    await _async_replaceable_run_account(hass, run_state, request)
                    if existing_user is not None
                    else None
                )
                if replaceable is None or replaceable.id != existing_user.id:
                    return self.json_message(msg("wrong_password", lang), status_code=401)
                if body.get("replace_account") is not True:
                    return web.json_response(
                        {
                            "code": "account_exists",
                            "hint": _mask_username(username),
                            "replaceable": True,
                            "message": msg(
                                "account_exists", lang, hint=_mask_username(username)
                            ),
                        },
                        status=409,
                    )
                if err := throttle(hass, "replace", limit=10, window_s=600, lang=lang):
                    return err
                await _async_delete_run_account(hass, provider, run_state, replaceable)
                if err := _check_not_completed(hass):  # belt and braces next to the lock
                    return err
                # The old account is gone: create the new one below.
                state, existing_user, credentials = await _async_account_state(
                    hass, provider, username
                )
        if state != "absent":
            if state == "linked":
                _LOGGER.info(
                    "onboarding: %s already exists and the password matched — "
                    "continuing with the existing account instead of failing the step",
                    username,
                )
                user = existing_user
            else:
                # A credential nobody owns: a request dropped between the
                # credential and the link. Give it the user it never got. NOT
                # `async_add_auth` again — the provider already has the name,
                # and asking for it twice is the 400 this branch replaces.
                _LOGGER.warning(
                    "onboarding: %s has a credential but no user (a dropped earlier "
                    "attempt) and the password matched — linking it now",
                    username,
                )
                # The dropped attempt also created the USER, before the credential.
                # Reuse it rather than make a second one — a user without any
                # credential cannot log in, so it is that attempt's leftover and
                # nobody else's. (Orphans are how thirteen "resident" users once
                # accumulated on one device.)
                user = await _async_orphan_named(hass, name) or await hass.auth.async_create_user(
                    name, group_ids=[GROUP_ID_USER]
                )
                await hass.auth.async_link_user(user, credentials)
        else:
            try:
                user, credentials = await asyncio.shield(
                    _async_create_account(hass, provider, name, username, password)
                )
                created_here = True
            except asyncio.CancelledError:
                raise  # the shielded creation still finishes; a retry adopts it
            except Exception:
                _LOGGER.exception(
                    "onboarding: account creation failed for %s — both halves "
                    "removed so the step can be retried", username,
                )
                return self.json_message(
                    msg("credential_failed", lang), status_code=400
                )

        # Create a linked Person (guaranteed fleet-wide — ADR-0006).
        await _async_create_linked_person(hass, name, user.id)

        # A resident starts with a 24-hour clock and day-month-year dates —
        # never over a choice the user already made (an adopted account keeps
        # its own). Never raises. See locale_defaults.
        await async_apply_resident_locale_defaults(hass, user.id)

        # Persist the site language (.storage/core.config). Best-effort: a
        # failed language write must not cost the tenant their new account.
        if hass.config.language != language:
            try:
                await hass.config.async_update(language=language)
            except Exception:
                _LOGGER.exception("could not set site language to %s", language)

        # ADR-0006 hybrid main-user flag: the FIRST tenant user created during
        # device onboarding auto-becomes the main user (master) IF no main-user
        # flag exists yet. fleet-manager can override/revoke later (it rewrites
        # the same file). Best-effort — a failure here must not break onboarding.
        try:
            existing = await hass.async_add_executor_job(_read_master_user_ids, hass)
            if not existing:
                await hass.async_add_executor_job(
                    _write_master_users, hass, {user.id}
                )
                _LOGGER.info(
                    "onboarding: auto-flagged first tenant user %s as main user", user.id
                )
        except Exception as err:
            _LOGGER.warning("onboarding: could not auto-flag main user: %s", err)

        # Mark account step as done
        state = _get_state(hass)
        store = _get_store(hass)
        # Record WHICH account the onboarding created (or adopted): the console
        # login's "as resident" signs in as this account and nothing else.
        record_account(state, user.id)
        if created_here:
            # Only an account THIS call created is ever replaceable.
            state[RUN_ACCOUNT_KEY] = user.id
        if "account" not in state.get("steps_done", []):
            state.setdefault("steps_done", []).append("account")

        # ADR-0006 matrix: every tenant user gets a personal dashboard,
        # assigned to them in the matrix. Best-effort (never raises); the
        # reconcile turns the assignment into native per-view visibility.
        personal_path = await dashboards.async_create_personal_dashboard(
            hass, state, user.id, name
        )
        await store.async_save(state)
        if personal_path:
            await _reconcile_dashboard_visibility(hass, personal_path, state)

        # Return auth_code so frontend can authenticate
        from homeassistant.components.auth import create_auth_code

        auth_code = create_auth_code(hass, client_id, credentials)

        _LOGGER.info("Created user via greenautarky onboarding: %s", name)

        return self.json({"auth_code": auth_code})


# ---------------------------------------------------------------------------
# Test/QA reset endpoint (admin-authenticated)
# ---------------------------------------------------------------------------


class GAOnboardingResetView(HomeAssistantView):
    """Reset GA onboarding state to allow re-running the wizard.

    Intended for QA and automated testing (e.g. ga-flasher stage 90).
    Requires admin authentication — the ga-flasher uses the admin token
    obtained during Phase 1 provisioning to call this endpoint.

    Resets: completed, gdpr_accepted, steps_done, consents, pin_verified, and
    the ``greenautarky_telemetry`` preferences (back to the wizard defaults).

    NEW RESIDENT = NEW CONSENT (Odoo #1695, decided 2026-11-09). A reset starts
    a NEW resident's run, and a consent is personal:

    * ``consents`` is cleared: an earlier resident's ``consents.gdpr`` must not
      satisfy the gate on ``complete`` for someone who never accepted.
    * the telemetry preferences return to the defaults the wizard starts from
      (Tier 1 on, Tier 2 off): the previous resident's Tier 2 opt-in must not
      keep the consent-based processing running for the next one.
    * ``pin_verified`` is cleared: the new resident proves physical access
      again. (The PIN file and the attempt/lock counters are NOT touched.)

    A QA or flasher path that needs any of these after a reset records it
    explicitly (verify the PIN, accept the GDPR step, set the telemetry step).
    """

    url = "/api/greenautarky_site/reset"
    name = "api:greenautarky_site:reset"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        """Reset onboarding state."""
        hass: HomeAssistant = request.app["hass"]

        # Require admin
        user = request["hass_user"]
        if not user.is_admin:
            return web.json_response({"message": "Admin required"}, status=403)

        state = _get_state(hass)
        store = _get_store(hass)

        # The telemetry preferences first. What holds: a telemetry failure
        # changes nothing (the wizard state is untouched, the caller can retry).
        # A failure saving the wizard state AFTER a successful telemetry reset
        # leaves telemetry reset and returns 500; retry is idempotent. A reset
        # that left the previous resident's opt-in running while reporting
        # success would be the defect this endpoint now exists to prevent.
        try:
            telemetry_reset = await _async_reset_telemetry_preferences(hass)
        except TelemetryTooOld:
            _LOGGER.error(
                "onboarding reset refused: greenautarky_telemetry cannot forget the "
                "recorded decision (no async_clear_preferences); update the component. "
                "Nothing was changed."
            )
            return web.json_response(
                {
                    "status": "error",
                    "code": "telemetry_component_outdated",
                    "message": (
                        "Telemetry could not be reset: the greenautarky_telemetry "
                        "component cannot forget the recorded decision and must "
                        "be updated. Nothing was changed."
                    ),
                },
                status=500,
            )
        except Exception:
            _LOGGER.exception("onboarding reset: telemetry preferences could not be reset")
            return web.json_response(
                {
                    "status": "error",
                    "code": "telemetry_reset_failed",
                    "message": "Telemetry preferences could not be reset; nothing was changed.",
                },
                status=500,
            )

        # Reset wizard state: new resident = new consent, new proof of access.
        state["completed"] = False
        state["gdpr_accepted"] = False
        state["steps_done"] = []
        state["consents"] = {}
        state.pop("pin_verified", None)  # legacy persisted flag, no longer used
        clear_sessions(hass)  # every browser must prove the PIN again
        state.pop(RUN_ACCOUNT_KEY, None)
        try:
            await store.async_save(state)
        except Exception:
            _LOGGER.exception(
                "onboarding reset: telemetry was reset but the wizard state could not be saved"
            )
            return web.json_response(
                {
                    "status": "error",
                    "code": "state_save_failed",
                    "message": (
                        "Telemetry was reset, but the wizard state could not be "
                        "saved. Retry the reset; it is idempotent."
                    ),
                },
                status=500,
            )

        # Re-register the sidebar panel if it was removed on completion.
        # Skip if already registered (e.g. onboarding was never completed).
        from homeassistant.components.frontend import DATA_PANELS

        # Relative import of our own package __init__ — works whether this
        # is loaded as a built-in (homeassistant.components.*) or a
        # custom_component (custom_components.*). Deferred (inside the
        # handler) to avoid a circular import: __init__.py imports this module.
        from .. import (
            PANEL_URL_PATH,
            _async_register_panel,
        )

        if PANEL_URL_PATH not in hass.data.get(DATA_PANELS, {}):
            await _async_register_panel(hass)

        _LOGGER.info("greenautarky onboarding state reset by %s", user.name)
        return self.json({"status": "ok", "telemetry_reset": telemetry_reset})
