"""The resident's Ethernet choice after onboarding (Settings, Odoo #2226).

The onboarding wizard asks once whether the device may also use the Ethernet
connection. This module lets the resident change that answer later, in
Settings: switch it on, and withdraw it again, with the SAME privacy notice (text
and version) the wizard showed, and the same consent record
(``consents.ethernet`` with ``value``, ``version`` and ``accepted_at``).

Withdrawing is the delicate half. It is REFUSED when the installation has no
mobile (LTE) connection declared, and when no working alternative connection
is up right now, measured on the device. A device must never end up offline.
That rule is enforced where the connection can be measured, on the host
(``ga-manage-ethernet withdraw``), and this module only carries the request
there and the answer back: the server side does not trust the card's switch.
If the host does not answer, nothing is withdrawn and nothing is recorded
(fail closed).

Open question, NOT decided here: where Ethernet is the only connection a
resident could withdraw consent from, it may be contract necessity rather than
consent that carries the processing. Until that is clarified the switch stays
locked in that case and the privacy wording for it is unchanged.

The Core container has no access to the host, so the bridge is a pair of files
in the config directory: a request Core writes, a result the host writes. The
host treats the request as untrusted input.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant

from .const import ETHERNET_NOTICE_VERSION
from .ethernet_host import HostUnavailable, async_host_request
from .household.masters import _async_is_master
from .store import _get_state, _get_store

_LOGGER = logging.getLogger(__name__)

# ─── The privacy notice: ONE source ─────────────────────────────────────────
# These are the strings of the wizard's Ethernet step
# (ui.panel.greenautarky_setup.ethernet.* in the committed wizard bundle),
# word for word. tests/test_ethernet_notice_matches_wizard.py reads the bundle
# and compares, and pins a hash per version: the text cannot change without a
# new version (const.ETHERNET_NOTICE_VERSION; Ethernet is not a versioned consent type since 2.17.0).
ETHERNET_NOTICE: dict[str, dict[str, str]] = {
    "de": {
        "header": "Netzwerk-Einstellungen",
        "intro": (
            "Ihr Gerät verbindet sich standardmäßig über Mobilfunk (LTE). Wenn Sie "
            "möchten, können Sie zusätzlich die Ethernet-Verbindung freigeben \u2013 dann "
            "ist Ihr Gerät auch über Ihr lokales Netzwerk erreichbar."
        ),
        "warning": "Hinweis: Ethernet ermöglicht den Zugriff über das lokale Netzwerk.",
        "toggle_heading": "Ethernet-Verbindung aktivieren",
        "toggle_description": (
            "Gerät über Ethernet im lokalen Netzwerk erreichbar machen"
        ),
    },
    "en": {
        "header": "Network settings",
        "intro": (
            "Your device connects via mobile network (LTE) by default. If you like, "
            "you can also enable the Ethernet connection \u2013 your device is then also "
            "reachable from your local network."
        ),
        "warning": "Note: Ethernet allows access over the local network.",
        "toggle_heading": "Enable Ethernet connection",
        "toggle_description": (
            "Make the device reachable over Ethernet on the local network"
        ),
    },
}

#: Shown next to the switch in Settings only (the wizard has no off-switch to
#: warn about). Not part of the versioned notice.
WITHDRAW_WARNING: dict[str, str] = {
    "de": (
        "Wenn Sie Ethernet abschalten und Ihr Gerät gerade darüber verbunden ist, "
        "kann die Verbindung unterbrochen werden. Das Gerät schaltet nur ab, wenn "
        "es gerade eine andere funktionierende Verbindung hat."
    ),
    "en": (
        "If you switch Ethernet off while your device is connected through it, the "
        "connection can be interrupted. The device only switches it off when it "
        "currently has another working connection."
    ),
}

#: Why the switch is locked or a withdrawal was refused. Keyed by the reason
#: the host (or this module) reports; unknown reasons fall back to "unknown".
REFUSAL_TEXT: dict[str, dict[str, str]] = {
    "no_lte": {
        "de": (
            "Für diese Installation ist kein Mobilfunk (LTE) eingerichtet. Ethernet "
            "ist dann die einzige Verbindung und kann nicht abgeschaltet werden."
        ),
        "en": (
            "No mobile (LTE) connection is set up for this installation. Ethernet is "
            "then the only connection and cannot be switched off."
        ),
    },
    "lte_unknown": {
        "de": (
            "Ob für diese Installation Mobilfunk eingerichtet ist, lässt sich gerade "
            "nicht feststellen. Ethernet bleibt aus Sicherheitsgründen an."
        ),
        "en": (
            "Whether mobile is set up for this installation cannot be determined "
            "right now. Ethernet stays on to be safe."
        ),
    },
    "no_alternative_uplink": {
        "de": (
            "Gerade ist keine andere funktionierende Verbindung (Mobilfunk oder WLAN) "
            "aktiv. Ethernet kann jetzt nicht abgeschaltet werden, sonst wäre das Gerät "
            "offline."
        ),
        "en": (
            "No other working connection (mobile or Wi-Fi) is active right now. "
            "Ethernet cannot be switched off, the device would go offline."
        ),
    },
    "uplink_lost_after_disable": {
        "de": (
            "Nach dem Abschalten war keine andere Verbindung mehr nutzbar. Ethernet "
            "wurde wieder eingeschaltet."
        ),
        "en": (
            "No other connection was usable after switching off. Ethernet was "
            "switched back on."
        ),
    },
    "forced": {
        "de": (
            "Ethernet ist für dieses Gerät vom Betreiber fest vorgegeben und kann hier "
            "nicht abgeschaltet werden."
        ),
        "en": (
            "Ethernet is set by the operator for this device and cannot be switched "
            "off here."
        ),
    },
    "host_unavailable": {
        "de": (
            "Das Gerät hat nicht rechtzeitig geantwortet. Es wurde nichts geändert."
        ),
        "en": "The device did not answer in time. Nothing was changed.",
    },
    "unknown": {
        "de": "Die Änderung ist nicht möglich. Es wurde nichts geändert.",
        "en": "The change is not possible. Nothing was changed.",
    },
}


async def _record_choice(store: Any, state: dict[str, Any], enable: bool) -> None:
    """Write ``consents.ethernet`` (value, version, accepted_at) and save.

    Deliberately NOT ``consent.async_record_consent``: Ethernet is no longer a
    versioned consent type (2.17.0, Odoo #2262), so recording it must neither
    require it nor create/clear a repair issue.
    """
    state.setdefault("consents", {})["ethernet"] = {
        "version": ETHERNET_NOTICE_VERSION,
        "accepted_at": datetime.now(UTC).isoformat(),
        "value": bool(enable),
    }
    await store.async_save(state)


def notice() -> dict[str, Any]:
    """The notice the resident agrees to, with the version it is recorded under."""
    return {"version": ETHERNET_NOTICE_VERSION, "text": ETHERNET_NOTICE}


def refusal_text(reason: str) -> dict[str, str]:
    return REFUSAL_TEXT.get(reason, REFUSAL_TEXT["unknown"])


# ─── The views ──────────────────────────────────────────────────────────────


async def _require_master_or_admin(
    request: web.Request,
) -> web.Response | None:
    hass: HomeAssistant = request.app["hass"]
    user = request["hass_user"]
    if getattr(user, "is_admin", False):
        return None
    if await _async_is_master(hass, getattr(user, "id", None)):
        return None
    return web.json_response({"message": "Master privileges required"}, status=403)


def _consent_view(state: dict[str, Any]) -> dict[str, Any] | None:
    rec = (state.get("consents") or {}).get("ethernet")
    if not isinstance(rec, dict):
        return None
    return {k: rec.get(k) for k in ("value", "version", "accepted_at")}


def _reason_body(reason: str) -> dict[str, Any]:
    return {"reason": reason, "reason_text": refusal_text(reason)}


class GAEthernetSettingsView(HomeAssistantView):
    """Master/admin: read and change the Ethernet choice (Settings)."""

    url = "/api/greenautarky_site/ethernet_settings"
    name = "api:greenautarky_site:ethernet_settings"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        """The notice, the recorded choice, and whether it can be withdrawn NOW."""
        hass: HomeAssistant = request.app["hass"]
        if err := await _require_master_or_admin(request):
            return err
        state = _get_state(hass)
        body: dict[str, Any] = {
            "notice": notice(),
            "withdraw_warning": WITHDRAW_WARNING,
            "consent": _consent_view(state),
        }
        try:
            check = await async_host_request(hass, "check")
        except HostUnavailable:
            _LOGGER.warning("ethernet settings: the host did not answer the check")
            body.update(
                host="unavailable",
                enabled=None,
                can_disable=False,
                **_reason_body("host_unavailable"),
            )
            return self.json(body)
        enabled = check.get("enabled")
        can = bool(check.get("can_withdraw")) and check.get("ok") is True
        reason = str(check.get("reason") or "unknown")
        body.update(host="ok", enabled=enabled, can_disable=can and bool(enabled))
        if not (can and bool(enabled)):
            # "already off" is not a refusal: nothing to explain on a switch
            # that is off. Everything else says why the switch is locked.
            if reason not in ("ok", "already_off"):
                body.update(_reason_body(reason))
        return self.json(body)

    async def post(self, request: web.Request) -> web.Response:
        """Switch Ethernet on, or withdraw the consent. Same record as the wizard."""
        hass: HomeAssistant = request.app["hass"]
        if err := await _require_master_or_admin(request):
            return err
        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict) or not isinstance(data.get("enable_ethernet"), bool):
            return web.json_response(
                {"message": "'enable_ethernet' (true|false) is required"}, status=400
            )
        enable = data["enable_ethernet"]
        state = _get_state(hass)
        store = _get_store(hass)

        try:
            answer = await async_host_request(hass, "enable" if enable else "withdraw")
        except HostUnavailable:
            _LOGGER.warning("ethernet settings: the host did not answer, nothing changed")
            return web.json_response(
                {"message": "host did not answer", **_reason_body("host_unavailable")},
                status=503,
            )

        if answer.get("ok") is not True:
            reason = str(answer.get("reason") or "unknown")
            _LOGGER.warning(
                "ethernet %s refused by the device: %s", "enable" if enable else "withdraw", reason
            )
            # Nothing was changed, so nothing is recorded: the record says what
            # is true on the device.
            return web.json_response(
                {"message": "refused", **_reason_body(reason)},
                status=502 if reason in ("enable_failed", "internal_error") else 409,
            )

        await _record_choice(store, state, enable)
        return self.json(
            {"status": "ok", "enabled": enable, "consent": _consent_view(state)}
        )
