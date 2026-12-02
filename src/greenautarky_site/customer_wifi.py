"""The resident's own Wi-Fi in Settings (Odoo #2227).

Priority of the uplinks stays Ethernet > the resident's Wi-Fi > the SIM via the
dongle's Wi-Fi. The iHost has ONE Wi-Fi radio, so the resident's Wi-Fi and the
dongle's access point are switched, never parallel. This module is only the
authenticated front door; the host does the switching (``ga-customer-wifi`` in
the OS image: a verified join with rollback, so a wrong password or a Wi-Fi
without internet falls back to the previous connection automatically).

THE SEAM
--------
Core has no host access. It drops ONE request file into its own private config
directory (``.storage/greenautarky_secrets``, root 0600 — NOT ``/share``, which
every add-on that declares ``share:rw`` can read) and the host's
``ga-customer-wifi.path`` unit picks it up, deletes it, and writes a result file
next to it. Result files carry a state and never an SSID or a password.

CREDENTIALS STAY ON THE DEVICE
------------------------------
Name and password of the resident's Wi-Fi are written only into that request
file, the file is deleted by the host as soon as it has read it (and by this
module when the host does not answer), and neither value is ever logged, kept
in the onboarding store (which ga_manager reads), or returned by an API. The
SSID is shown back to the resident from a second private file next to the
request, for display only.

WHO MAY
-------
A master user or a Home Assistant administrator, checked on the server. The
Settings card hides the form for everyone else, but that is convenience, not
the boundary.

VALIDATION (mirrored in the OS helper, which does not trust this module)
-----------------------------------------------------------------------
* SSID: 1..32 bytes (UTF-8), no control characters.
* Password: 8..63 printable ASCII without leading/trailing space, or exactly 64
  hex digits. Nothing is ever put into a shell by this module; the host reads
  the request as JSON and hands every value to nmcli as one argument.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant

from .household.masters import _async_is_master
from .store import _get_state, _get_store

_LOGGER = logging.getLogger(__name__)

SECRETS_DIR = ".storage/greenautarky_secrets"
REQUEST_FILE = "customer-wifi-request.json"
RESULT_FILE = "customer-wifi-result.json"
STATE_FILE = "customer-wifi-state.json"
REQUEST_SCHEMA_VERSION = 1
# A request the host has not taken within this long is stale: the host is
# older than this feature, or its path unit is not running. The request (which
# holds the password) is deleted and the resident is told.
REQUEST_STALE_S = 90

# The privacy notice shown with the form, and its version. Recorded when the
# resident submits, like the wizard records the Ethernet consent
# (value + text version + timestamp). Bump the version when the text changes.
NOTICE_VERSION = 1
NOTICE_TEXT = {
    "de": (
        "Sie können Ihr eigenes WLAN hinterlegen. Ihr Gerät nutzt dann Ihr WLAN "
        "vor dem Mobilfunk (LTE); Ethernet hat weiterhin Vorrang. Hinweis: Name "
        "und Passwort Ihres WLANs bleiben ausschließlich auf diesem Gerät "
        "gespeichert und werden nie an GreenAutarky übertragen. Ist das WLAN "
        "nicht erreichbar, das Passwort falsch oder hat es kein Internet, "
        "wechselt das Gerät automatisch zurück. Beim Wechsel kann die "
        "Verbindung kurz unterbrochen sein. Sie können das WLAN jederzeit "
        "wieder entfernen."
    ),
    "en": (
        "You can add your own Wi-Fi. Your device then uses your Wi-Fi before "
        "mobile (LTE); Ethernet still comes first. Note: the name and "
        "password of your Wi-Fi are stored only on this device and are never "
        "sent to GreenAutarky. If the Wi-Fi is out of range, the password is "
        "wrong or it has no internet, the device switches back automatically. "
        "The connection can drop briefly while it switches. You can remove "
        "the Wi-Fi at any time."
    ),
}

_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")


# --------------------------------------------------------------- validation
def validate_ssid(ssid: Any) -> str | None:
    """Return a problem code, or None when the SSID is acceptable."""
    if not isinstance(ssid, str) or not ssid:
        return "ssid_missing"
    if len(ssid.encode("utf-8")) > 32:
        return "ssid_too_long"
    if any(ord(c) < 32 or ord(c) == 127 for c in ssid):
        return "ssid_control_characters"
    return None


def validate_psk(psk: Any) -> str | None:
    """Return a problem code, or None when the password is acceptable."""
    if not isinstance(psk, str) or not psk:
        return "psk_missing"
    if _HEX64.match(psk):
        return None
    if not all(32 <= ord(c) <= 126 for c in psk):
        return "psk_characters"
    if not 8 <= len(psk) <= 63:
        return "psk_length"
    if psk[0] == " " or psk[-1] == " ":
        return "psk_edge_space"
    return None


# ------------------------------------------------------------------- files
def _secrets_dir(hass: HomeAssistant) -> Path:
    return Path(hass.config.path(SECRETS_DIR))


def _write_private(path: Path, payload: dict[str, Any]) -> None:
    """Atomic 0600 write (SYNC — executor). The host's path unit fires on the
    rename into place, so it can never see a half-written request."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name("." + path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(payload, fh)
    os.replace(tmp, path)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _request_age_s(path: Path) -> float | None:
    try:
        return time.time() - path.stat().st_mtime
    except OSError:
        return None


def _snapshot(hass: HomeAssistant) -> dict[str, Any]:
    """What the UI needs, built from the private files (SYNC — executor).

    Also settles bookkeeping: a stale request is deleted (it holds the
    password), and the displayed SSID follows the host's answer.
    """
    d = _secrets_dir(hass)
    req, res, st = d / REQUEST_FILE, d / RESULT_FILE, d / STATE_FILE
    state = _read_json(st) or {}
    result = _read_json(res)
    pending = req.exists()
    host_unavailable = False

    if pending:
        age = _request_age_s(req)
        if age is not None and age > REQUEST_STALE_S:
            try:
                req.unlink()
            except OSError:
                pass
            pending = False
            host_unavailable = True
            _LOGGER.warning(
                "customer Wi-Fi: the host did not take the request within %ss; "
                "request deleted (is ga-customer-wifi.path installed?)",
                REQUEST_STALE_S,
            )
            state.pop("pending", None)
            _write_private(st, state)

    pend = state.get("pending")
    if result and pend and result.get("id") == pend.get("id"):
        outcome = result.get("state")
        if pend.get("op") == "set" and outcome in ("connected", "no_internet"):
            state["ssid"] = pend.get("ssid")
        elif pend.get("op") == "forget" and outcome == "forgotten":
            state.pop("ssid", None)
        state.pop("pending", None)
        _write_private(st, state)

    return {
        "configured": bool(state.get("ssid")),
        "ssid": state.get("ssid"),
        "pending": pending,
        "host_unavailable": host_unavailable,
        "result": (
            {
                "id": result.get("id"),
                "state": result.get("state"),
                "detail": result.get("detail"),
                "at": result.get("at"),
            }
            if result
            else None
        ),
    }


def _submit(hass: HomeAssistant, payload: dict[str, Any], ssid: str | None) -> None:
    """Queue a request (SYNC — executor): remember what is pending, write it."""
    d = _secrets_dir(hass)
    st = d / STATE_FILE
    state = _read_json(st) or {}
    state["pending"] = {"id": payload["id"], "op": payload["op"], "ssid": ssid}
    _write_private(st, state)
    # a stale answer to an earlier request must not be mistaken for this one
    try:
        (d / RESULT_FILE).unlink()
    except OSError:
        pass
    _write_private(d / REQUEST_FILE, payload)


# ------------------------------------------------------------------- views
async def _require_wifi_user(request: web.Request) -> web.Response | None:
    """None when the caller is a master user or an administrator, else 403."""
    hass: HomeAssistant = request.app["hass"]
    user = request["hass_user"]
    if getattr(user, "is_admin", False):
        return None
    if await _async_is_master(hass, getattr(user, "id", None)):
        return None
    return web.json_response(
        {"message": "Master or administrator privileges required"}, status=403
    )


def _notice() -> dict[str, Any]:
    return {"version": NOTICE_VERSION, "text": NOTICE_TEXT}


class GACustomerWifiView(HomeAssistantView):
    """GET the notice + state, POST a new Wi-Fi, DELETE the saved one."""

    url = "/api/greenautarky_site/wifi"
    name = "api:greenautarky_site:wifi"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        """Notice text/version, whether a Wi-Fi is saved, the last answer."""
        if err := await _require_wifi_user(request):
            return err
        hass: HomeAssistant = request.app["hass"]
        snap = await hass.async_add_executor_job(_snapshot, hass)
        snap["notice"] = _notice()
        return self.json(snap)

    async def post(self, request: web.Request) -> web.Response:
        """Validate, record the notice, queue the join. 202 = accepted, not done."""
        if err := await _require_wifi_user(request):
            return err
        hass: HomeAssistant = request.app["hass"]
        try:
            body = await request.json()
        except ValueError:
            return web.json_response({"message": "Invalid JSON"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"message": "Invalid JSON"}, status=400)

        if body.get("notice_version") != NOTICE_VERSION:
            return web.json_response(
                {
                    "message": "The privacy notice changed; reload and confirm it",
                    "notice_version": NOTICE_VERSION,
                },
                status=409,
            )
        if body.get("accepted") is not True:
            return web.json_response(
                {"message": "The privacy notice must be confirmed"}, status=400
            )
        ssid, psk = body.get("ssid"), body.get("psk")
        problem = validate_ssid(ssid) or validate_psk(psk)
        if problem:
            # the code names the rule, never the value
            return web.json_response(
                {"message": "Invalid Wi-Fi data", "code": problem}, status=400
            )

        snap = await hass.async_add_executor_job(_snapshot, hass)
        if snap["pending"]:
            return web.json_response(
                {"message": "Another Wi-Fi change is still being applied"}, status=409
            )

        # Record the acknowledgement like the wizard records a consent: value,
        # text version, timestamp. No SSID, no password: this store is read by
        # ga_manager.
        state, store = _get_state(hass), _get_store(hass)
        state["customer_wifi_notice"] = {
            "version": NOTICE_VERSION,
            "accepted_at": datetime.now(UTC).isoformat(),
        }
        await store.async_save(state)

        payload = {
            "v": REQUEST_SCHEMA_VERSION,
            "op": "set",
            "id": secrets.token_hex(12),
            "ssid": ssid,
            "psk": psk,
        }
        try:
            await hass.async_add_executor_job(_submit, hass, payload, ssid)
        except OSError as err:
            _LOGGER.error(
                "customer Wi-Fi: could not queue the request: %s", type(err).__name__
            )
            return web.json_response(
                {"message": "Could not queue the request"}, status=500
            )
        _LOGGER.info("customer Wi-Fi: request %s queued", payload["id"])
        return self.json({"status": "accepted", "id": payload["id"]}, status_code=202)

    async def delete(self, request: web.Request) -> web.Response:
        """Remove the saved Wi-Fi (the host refuses when it is the only way out)."""
        if err := await _require_wifi_user(request):
            return err
        hass: HomeAssistant = request.app["hass"]
        snap = await hass.async_add_executor_job(_snapshot, hass)
        if snap["pending"]:
            return web.json_response(
                {"message": "Another Wi-Fi change is still being applied"}, status=409
            )
        payload = {
            "v": REQUEST_SCHEMA_VERSION,
            "op": "forget",
            "id": secrets.token_hex(12),
        }
        try:
            await hass.async_add_executor_job(_submit, hass, payload, None)
        except OSError as err:
            _LOGGER.error(
                "customer Wi-Fi: could not queue the request: %s", type(err).__name__
            )
            return web.json_response(
                {"message": "Could not queue the request"}, status=500
            )
        return self.json({"status": "accepted", "id": payload["id"]}, status_code=202)
