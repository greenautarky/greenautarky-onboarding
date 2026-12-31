"""PIN-based password reset for locked-out tenant users.

Unauthenticated but gated by the same sticker PIN as onboarding, with
its own exponential-backoff rate limit. Only tenant users
(GROUP_ID_USER) can be reset — admin accounts are excluded and managed
via flasher/SSH.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import re
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from aiohttp import web
from homeassistant.auth.providers.homeassistant import InvalidUser
from homeassistant.components import persistent_notification
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from ..const import PIN_MAX_DELAY, SUB_USER_MIN_PASSWORD_LEN
from ..store import _async_get_hass_provider, _get_state, _get_store
from .messages import lang_of, msg
from .pin import _pin_file_path, _pin_required

_LOGGER = logging.getLogger(__name__)

#: F3a (2.12.13, Odoo #1895): a password reset behind the sticker PIN ALONE was
#: switched off over HTTP. The PIN is permanent (printed on the label, never
#: rotated), so "label in hand" is enough to take over a tenant account.
#:
#: 2.17.3 (owner decision 2026-12-16): ON again, because a resident who forgot
#: the password had no way back in. F3a is ACCEPTED RISK until the press-to-confirm
#: on the device key (Odoo #1915, V1.7) replaces this. Safeguards that come with
#: it: an audit line for every attempt (``_audit``) and a notification for the
#: residents after every success (``_notify_residents``). The switch stays as a
#: kill switch: False answers 403 ``password_reset_disabled`` on both endpoints.
PIN_ONLY_RESET_ENABLED = True


def _pin_only_reset_disabled() -> web.Response | None:
    if PIN_ONLY_RESET_ENABLED:
        return None
    return web.json_response(
        {
            "error": "Password reset is currently unavailable",
            "code": "password_reset_disabled",
            "message": (
                "Resetting a password with the device PIN is disabled. "
                "Please contact support to regain access to your account."
            ),
        },
        status=403,
    )


_SOURCE_OK = re.compile(r"^[0-9A-Fa-f:.%]{1,64}$")


def _audit(
    request: Any, action: str, outcome: str, user_id: str | None = None
) -> None:
    """One audit line per attempt, success and refusal.

    ``GA-AUDIT password_reset action=<users|reset> outcome=<...> user_id=<id|->
    source=<ip|-> time=<UTC iso>``. WARNING so it survives a raised log level.
    Never the PIN, a password, or the typed username (attacker-controlled text):
    ``user_id`` is Home Assistant's own id and only set once the target is resolved.
    """
    remote = getattr(request, "remote", None)
    source = remote if isinstance(remote, str) and _SOURCE_OK.fullmatch(remote) else "-"
    _LOGGER.warning(
        "GA-AUDIT password_reset action=%s outcome=%s user_id=%s source=%s time=%s",
        action,
        outcome,
        user_id or "-",
        source,
        datetime.now(UTC).isoformat(timespec="seconds"),
    )


def _attempt_lock(hass: HomeAssistant) -> asyncio.Lock:
    """One lock for both endpoints: lock check -> PIN verify -> counter update is
    a single step. Without it a parallel burst passes the lock check before the
    first wrong PIN has been counted."""
    return hass.data.setdefault("greenautarky_site_pw_reset_lock", asyncio.Lock())


def _notify_residents(hass: HomeAssistant) -> None:
    """Tell the residents their password was just reset (persistent notification).

    One notification per reset (own id): a second reset must not overwrite the
    first notice. A failure here is loud but never undoes the reset that already
    happened.
    """
    try:
        when = dt_util.as_local(dt_util.utcnow()).strftime("%Y-%m-%d %H:%M")
        persistent_notification.async_create(
            hass,
            f"Your password was reset on {when}. If this was not you, contact support.",
            title="Password reset",
            notification_id=f"greenautarky_site_password_reset_{secrets.token_hex(4)}",
        )
    except Exception:  # the audit line is the record of last resort
        _LOGGER.exception("could not create the password-reset notification")


# Load HTML templates once at import time
_PW_RESET_HTML = (Path(__file__).parent.parent / "password_reset_page.html").read_text(
    encoding="utf-8"
)

# ---------------------------------------------------------------------------
# Password reset (unauthenticated — PIN-based, for locked-out users)
# ---------------------------------------------------------------------------


def _check_pw_reset_rate_limit(
    state: dict[str, Any],
) -> web.Response | None:
    """Check password reset rate limit. Returns 429 response if locked."""
    locked_until = state.get("pw_reset_pin_locked_until")
    if locked_until:
        remaining = (
            datetime.fromisoformat(locked_until) - datetime.now(UTC)
        ).total_seconds()
        if remaining > 0:
            return web.json_response(
                {
                    "status": "locked",
                    "message": "Too many attempts",
                    "retry_after": int(remaining),
                },
                status=429,
            )
    return None


def _verify_pw_reset_pin(
    hass: HomeAssistant,
    state: dict[str, Any],
    submitted_pin: str,
) -> bool:
    """Verify PIN for password reset. Returns True if correct."""
    pin_path = _pin_file_path(hass)
    if not pin_path.exists():
        return False
    stored_pin = pin_path.read_text().strip()
    clean_pin = submitted_pin.strip().replace("-", "")
    return hmac.compare_digest(clean_pin.encode(), stored_pin.encode())


def _revoke_refresh_tokens(hass: HomeAssistant, user: Any) -> int:
    """Revoke every refresh token of ``user``. Returns how many were revoked.

    ``async_remove_refresh_token`` also fires the token's revoke callbacks,
    which close websocket connections opened with it.
    """
    tokens = list(user.refresh_tokens.values())
    for token in tokens:
        hass.auth.async_remove_refresh_token(token)
    return len(tokens)


class GAPasswordResetPageView(HomeAssistantView):
    """Serve the standalone password reset page."""

    url = "/greenautarky-password-reset"
    name = "greenautarky_site:password_reset_page"
    requires_auth = False

    async def get(self, request: web.Request) -> web.Response:
        """Serve the password reset page HTML."""
        return web.Response(text=_PW_RESET_HTML, content_type="text/html")


class GAPasswordResetUsersView(HomeAssistantView):
    """Return list of resettable users after PIN verification.

    Only tenant users (GROUP_ID_USER) are returned — admin accounts
    are excluded and managed via flasher/SSH.
    """

    url = "/api/greenautarky_site/password_reset/users"
    name = "api:greenautarky_site:password_reset:users"
    requires_auth = False

    async def post(self, request: web.Request) -> web.Response:
        """Return resettable users after verifying PIN."""
        if err := _pin_only_reset_disabled():
            return err
        hass: HomeAssistant = request.app["hass"]
        body = await request.json()
        async with _attempt_lock(hass):
            return await self._post(request, hass, body)

    async def _post(
        self, request: web.Request, hass: HomeAssistant, body: Any
    ) -> web.Response:
        state = _get_state(hass)
        store = _get_store(hass)

        # Rate limit check
        if err := _check_pw_reset_rate_limit(state):
            _audit(request, "users", "refused_locked")
            return err

        submitted_pin = body.get("pin", "")

        # PIN file must exist
        if not _pin_required(hass):
            _audit(request, "users", "refused_no_pin")
            return self.json(
                {"error": "No PIN configured on this device"}, status_code=404
            )

        if not _verify_pw_reset_pin(hass, state, submitted_pin):
            # Increment attempts with exponential backoff
            attempts = state.get("pw_reset_pin_attempts", 0) + 1
            state["pw_reset_pin_attempts"] = attempts
            delay = 0
            if attempts >= 2:
                delay = min(5 * (2 ** (attempts - 2)), PIN_MAX_DELAY)
                lock_time = datetime.now(UTC) + timedelta(seconds=delay)
                state["pw_reset_pin_locked_until"] = lock_time.isoformat()
            await store.async_save(state)
            _LOGGER.warning(
                "Invalid password reset PIN attempt %d (next retry in %ds)",
                attempts,
                delay,
            )
            _audit(request, "users", "refused_wrong_pin")
            return self.json(
                {
                    "status": "error",
                    "message": "Invalid PIN",
                    "retry_after": delay,
                    "attempts": attempts,
                },
                status_code=401,
            )

        # PIN correct — collect resettable users
        provider = _async_get_hass_provider(hass)
        await provider.async_initialize()

        users = []
        for user in await hass.auth.async_get_users():
            if user.system_generated:
                continue
            if user.is_admin:
                continue
            # Must have homeassistant auth credentials
            username = None
            for cred in user.credentials:
                if cred.auth_provider_type == "homeassistant":
                    username = cred.data.get("username")
                    break
            if username:
                users.append({"name": user.name, "username": username})

        _audit(request, "users", "ok")
        return self.json({"status": "ok", "users": users})


class GAPasswordResetView(HomeAssistantView):
    """Reset a tenant user's password after PIN verification.

    Only GROUP_ID_USER accounts can be reset — admin accounts are
    protected and managed via flasher/SSH.
    """

    url = "/api/greenautarky_site/password_reset"
    name = "api:greenautarky_site:password_reset"
    requires_auth = False

    async def post(self, request: web.Request) -> web.Response:
        """Reset password after PIN verification."""
        if err := _pin_only_reset_disabled():
            return err
        hass: HomeAssistant = request.app["hass"]
        body = await request.json()
        async with _attempt_lock(hass):
            return await self._post(request, hass, body)

    async def _post(
        self, request: web.Request, hass: HomeAssistant, body: Any
    ) -> web.Response:
        state = _get_state(hass)
        store = _get_store(hass)

        # Rate limit check
        if err := _check_pw_reset_rate_limit(state):
            _audit(request, "reset", "refused_locked")
            return err

        submitted_pin = body.get("pin", "")
        username = body.get("username", "").strip()
        new_password = body.get("new_password", "")

        if not username or not new_password:
            _audit(request, "reset", "refused_bad_request")
            return self.json(
                {"error": "username and new_password are required"},
                status_code=400,
            )

        # PIN file must exist
        if not _pin_required(hass):
            _audit(request, "reset", "refused_no_pin")
            return self.json(
                {"error": "No PIN configured on this device"}, status_code=404
            )

        # Verify PIN
        if not _verify_pw_reset_pin(hass, state, submitted_pin):
            attempts = state.get("pw_reset_pin_attempts", 0) + 1
            state["pw_reset_pin_attempts"] = attempts
            delay = 0
            if attempts >= 2:
                delay = min(5 * (2 ** (attempts - 2)), PIN_MAX_DELAY)
                lock_time = datetime.now(UTC) + timedelta(seconds=delay)
                state["pw_reset_pin_locked_until"] = lock_time.isoformat()
            await store.async_save(state)
            _LOGGER.warning(
                "Invalid password reset PIN attempt %d (next retry in %ds)",
                attempts,
                delay,
            )
            _audit(request, "reset", "refused_wrong_pin")
            return self.json(
                {
                    "status": "error",
                    "message": "Invalid PIN",
                    "retry_after": delay,
                    "attempts": attempts,
                },
                status_code=401,
            )

        # Verify user is a tenant (GROUP_ID_USER), not admin or system
        target_user = None
        for user in await hass.auth.async_get_users():
            if user.system_generated or user.is_admin:
                continue
            for cred in user.credentials:
                if (
                    cred.auth_provider_type == "homeassistant"
                    and cred.data.get("username") == username
                ):
                    target_user = user
                    break
            if target_user:
                break

        if target_user is None:
            _audit(request, "reset", "refused_unknown_user")
            return self.json(
                {"error": "User not found or not resettable"},
                status_code=404,
            )

        # Same minimum as for every password that is being set (the page asks for
        # it too). After the PIN check, so a PIN attempt is counted as before.
        if len(str(new_password)) < SUB_USER_MIN_PASSWORD_LEN:
            _audit(request, "reset", "refused_short_password", target_user.id)
            return self.json(
                {
                    "error": msg(
                        "password_too_short",
                        lang_of(body.get("language")),
                        min=SUB_USER_MIN_PASSWORD_LEN,
                    )
                },
                status_code=400,
            )

        # Change password
        provider = _async_get_hass_provider(hass)
        try:
            await provider.async_change_password(username, new_password)
        except InvalidUser:
            _audit(request, "reset", "refused_unknown_user", target_user.id)
            return self.json(
                {"error": "User not found in auth provider"},
                status_code=404,
            )

        # The password is already changed: record and announce it NOW, before
        # the session revoke and the state save, so a failure in either cannot
        # leave a reset with no trace.
        _audit(request, "reset", "ok", target_user.id)
        _notify_residents(hass)

        # A reset ends the user's sessions (ADR-0040 D6): every refresh token
        # of THIS user is revoked, so a device still logged in with the old
        # password is logged out. Other users' tokens are not touched.
        revoked = _revoke_refresh_tokens(hass, target_user)

        # Reset PIN attempt counter on success
        state["pw_reset_pin_attempts"] = 0
        state["pw_reset_pin_locked_until"] = None
        await store.async_save(state)

        _LOGGER.info(
            "Password reset via PIN for user %s; %d session(s) ended",
            target_user.id,
            revoked,
        )
        return self.json({"status": "ok"})
