"""The resident's Ethernet choice after onboarding (Settings, Odoo #2226).

What is pinned here, as behaviour at the route:

* only a tenant master or an admin may read or change it;
* the SAME consent record as the wizard (``consents.ethernet`` with ``value``,
  ``version``, ``accepted_at``) on every successful change, on AND off;
* withdrawing is REFUSED, server side, whenever the device says so (no LTE, no
  working alternative uplink, an operator override, an alternative that died
  with Ethernet), and then NOTHING is recorded: the record says what is true;
* a host that does not answer changes nothing and records nothing (fail closed);
* the card's switch is not the guard: a client cannot talk the route past it.

The host's answers are the REAL ones: tests/fixtures/ethernet_host_answers.json
is dumped by the OS suite tests/ga_tests/ethernet_withdraw (GA_ETHW_DUMP) from
the real ``ga-manage-ethernet``, so the shape the route reads is the shape the
host writes (producer + consumer + fixture at the seam).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from test_rooms import _User

from greenautarky_site import ethernet_settings as es
from greenautarky_site.const import DOMAIN, ETHERNET_NOTICE_VERSION
from greenautarky_site.ethernet_host import HostUnavailable
from greenautarky_site.ethernet_settings import GAEthernetSettingsView

# Pinned, never derived from the code under test.
ANSWERS = json.loads(
    (Path(__file__).parent / "fixtures" / "ethernet_host_answers.json").read_text()
)
WIZARD_VERSION = 1


class _FakeStore:
    def __init__(self) -> None:
        self.saved: dict[str, Any] | None = None

    async def async_save(self, data: dict[str, Any]) -> None:
        self.saved = data


class _Req:
    def __init__(self, hass, body=None, user=None, *, raw=None) -> None:
        self.app = {"hass": hass}
        self._body = body
        self._raw = raw
        self._items = {"hass_user": user}

    async def json(self) -> Any:
        if self._raw is not None:
            raise ValueError("not json")
        return self._body

    def __getitem__(self, k: str) -> Any:
        return self._items[k]


def _seed(hass, consents: dict | None = None) -> dict[str, Any]:
    st: dict[str, Any] = {"completed": True, "consents": consents or {}}
    hass.data[DOMAIN] = {"store": _FakeStore(), "state": st}
    return st


def _master(hass, uid="master-1"):
    path = Path(hass.config.path("ga/ga-master-users.json"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"masters": [{"ha_user_id": uid}]}))
    return _User(uid)


@pytest.fixture(autouse=True)
def _clean_master_file(hass):
    yield
    Path(hass.config.path("ga/ga-master-users.json")).unlink(missing_ok=True)


class _Host:
    """The device, answering from the real fixtures. Records what was asked."""

    def __init__(self, monkeypatch, answers: dict[str, Any] | None) -> None:
        self.calls: list[str] = []
        self.answers = answers

        async def _ask(_hass, action, timeout_s=None):
            self.calls.append(action)
            if self.answers is None:
                raise HostUnavailable("no answer")
            return self.answers[action]

        monkeypatch.setattr(es, "async_host_request", _ask)


def _body(resp) -> dict[str, Any]:
    return json.loads(resp.body)


# ─── who may ─────────────────────────────────────────────────────────────────


async def test_a_sub_user_may_neither_read_nor_change(hass, monkeypatch):
    _seed(hass)
    _master(hass)
    host = _Host(monkeypatch, {"check": ANSWERS["check_ok"], "withdraw": ANSWERS["withdraw_ok"]})
    stranger = _User("someone-else")
    assert (await GAEthernetSettingsView().get(_Req(hass, user=stranger))).status == 403
    resp = await GAEthernetSettingsView().post(
        _Req(hass, {"enable_ethernet": False}, stranger)
    )
    assert resp.status == 403
    assert host.calls == [], "a refused caller must not reach the device"


async def test_a_master_and_an_admin_may(hass, monkeypatch):
    _seed(hass)
    master = _master(hass)
    _Host(monkeypatch, {"check": ANSWERS["check_ok"], "withdraw": ANSWERS["withdraw_ok"], "enable": {"ok": True}})
    assert (await GAEthernetSettingsView().get(_Req(hass, user=master))).status == 200
    admin = _User("admin-1", is_admin=True)
    assert (await GAEthernetSettingsView().get(_Req(hass, user=admin))).status == 200


# ─── the notice and the record are the wizard's ──────────────────────────────


async def test_get_serves_the_wizards_notice_at_the_wizards_version(hass, monkeypatch):
    _seed(hass)
    master = _master(hass)
    _Host(monkeypatch, {"check": ANSWERS["check_ok"]})
    body = _body(await GAEthernetSettingsView().get(_Req(hass, user=master)))
    assert body["notice"]["version"] == WIZARD_VERSION == ETHERNET_NOTICE_VERSION
    assert body["notice"]["text"]["en"]["toggle_heading"] == "Enable Ethernet connection"
    assert body["notice"]["text"]["de"]["toggle_heading"] == "Ethernet-Verbindung aktivieren"


@pytest.mark.parametrize("enable", [True, False])
async def test_a_change_is_recorded_like_the_wizard_does(hass, monkeypatch, enable):
    st = _seed(hass)
    master = _master(hass)
    _Host(monkeypatch, {"enable": {"ok": True, "enabled": True}, "withdraw": ANSWERS["withdraw_ok"]})
    resp = await GAEthernetSettingsView().post(_Req(hass, {"enable_ethernet": enable}, master))
    assert resp.status == 200
    rec = st["consents"]["ethernet"]
    assert rec["value"] is enable
    assert rec["version"] == WIZARD_VERSION
    assert isinstance(rec["accepted_at"], str) and rec["accepted_at"]
    assert hass.data[DOMAIN]["store"].saved is st, "the record is persisted"


@pytest.mark.parametrize("enable", [True, False])
async def test_recording_the_choice_never_makes_ethernet_a_required_consent(hass, monkeypatch, enable):
    """#100 (Odoo #2262): ethernet is not a consent type. A resident's change in
    Settings must not bring back a repair issue or a wizard requirement."""
    from greenautarky_site.consent import get_outdated_consents
    from greenautarky_site.const import CONSENT_TYPES, REQUIRED_FOR_COMPLETE

    st = _seed(hass, {"gdpr": {"version": CONSENT_TYPES["gdpr"]}})
    master = _master(hass)
    _Host(monkeypatch, {"enable": {"ok": True, "enabled": True}, "withdraw": ANSWERS["withdraw_ok"]})
    resp = await GAEthernetSettingsView().post(_Req(hass, {"enable_ethernet": enable}, master))
    assert resp.status == 200
    assert "ethernet" not in CONSENT_TYPES
    assert "ethernet" not in REQUIRED_FOR_COMPLETE
    assert get_outdated_consents(st) == {}


# ─── withdrawing: allowed ────────────────────────────────────────────────────


async def test_withdraw_allowed_when_lte_is_there_and_an_alternative_is_up(hass, monkeypatch):
    st = _seed(hass, {"ethernet": {"version": 1, "accepted_at": "x", "value": True}})
    master = _master(hass)
    host = _Host(monkeypatch, {"check": {**ANSWERS["check_ok"]}, "withdraw": ANSWERS["withdraw_ok"]})
    got = _body(await GAEthernetSettingsView().get(_Req(hass, user=master)))
    assert got["can_disable"] is True and "reason" not in got
    resp = await GAEthernetSettingsView().post(_Req(hass, {"enable_ethernet": False}, master))
    assert resp.status == 200
    assert st["consents"]["ethernet"]["value"] is False
    assert host.calls == ["check", "withdraw"]


# ─── withdrawing: refused, server side, nothing recorded ─────────────────────

REFUSALS = [
    ("withdraw_no_lte", "no_lte"),
    ("withdraw_no_alternative", "no_alternative_uplink"),
    ("withdraw_forced", "forced"),
    ("withdraw_rolled_back", "uplink_lost_after_disable"),
]


@pytest.mark.parametrize(("fixture", "reason"), REFUSALS)
async def test_withdraw_is_refused_and_nothing_is_recorded(hass, monkeypatch, fixture, reason):
    before = {"version": 1, "accepted_at": "2026-11-01T00:00:00+00:00", "value": True}
    st = _seed(hass, {"ethernet": dict(before)})
    master = _master(hass)
    _Host(monkeypatch, {"withdraw": ANSWERS[fixture]})
    resp = await GAEthernetSettingsView().post(_Req(hass, {"enable_ethernet": False}, master))
    assert resp.status == 409
    body = _body(resp)
    assert body["reason"] == reason
    assert body["reason_text"]["de"] and body["reason_text"]["en"], "the card needs words"
    assert st["consents"]["ethernet"] == before, "a refused withdrawal changes no record"
    assert hass.data[DOMAIN]["store"].saved is None, "...and saves nothing"


@pytest.mark.parametrize(("fixture", "reason"), REFUSALS[:3])
async def test_get_locks_the_switch_and_says_why(hass, monkeypatch, fixture, reason):
    _seed(hass, {"ethernet": {"version": 1, "accepted_at": "x", "value": True}})
    master = _master(hass)
    _Host(monkeypatch, {"check": ANSWERS[fixture]})
    body = _body(await GAEthernetSettingsView().get(_Req(hass, user=master)))
    assert body["can_disable"] is False
    assert body["reason"] == reason
    assert body["reason_text"]["en"]


async def test_a_client_cannot_talk_the_route_past_the_guard(hass, monkeypatch):
    """The card's switch is UI. Extra fields, a stale GET, a replay: still refused."""
    st = _seed(hass, {"ethernet": {"version": 1, "accepted_at": "x", "value": True}})
    master = _master(hass)
    _Host(monkeypatch, {"withdraw": ANSWERS["withdraw_no_lte"]})
    for body in (
        {"enable_ethernet": False, "force": True},
        {"enable_ethernet": False, "can_disable": True, "reason": "ok"},
        {"enable_ethernet": False, "override": "force-config"},
    ):
        resp = await GAEthernetSettingsView().post(_Req(hass, body, master))
        assert resp.status == 409, body
    assert st["consents"]["ethernet"]["value"] is True


async def test_already_off_is_not_a_refusal(hass, monkeypatch):
    _seed(hass, {"ethernet": {"version": 1, "accepted_at": "x", "value": False}})
    master = _master(hass)
    _Host(monkeypatch, {"check": ANSWERS["withdraw_already_off"]})
    body = _body(await GAEthernetSettingsView().get(_Req(hass, user=master)))
    assert body["enabled"] is False and body["can_disable"] is False
    assert "reason" not in body, "a switch that is off needs no explanation"


# ─── the host does not answer ────────────────────────────────────────────────


async def test_no_answer_from_the_host_changes_and_records_nothing(hass, monkeypatch):
    before = {"version": 1, "accepted_at": "x", "value": True}
    st = _seed(hass, {"ethernet": dict(before)})
    master = _master(hass)
    _Host(monkeypatch, None)
    resp = await GAEthernetSettingsView().post(_Req(hass, {"enable_ethernet": False}, master))
    assert resp.status == 503 and _body(resp)["reason"] == "host_unavailable"
    assert st["consents"]["ethernet"] == before
    got = _body(await GAEthernetSettingsView().get(_Req(hass, user=master)))
    assert got["host"] == "unavailable" and got["can_disable"] is False


async def test_a_failed_enable_is_not_recorded_as_consent(hass, monkeypatch):
    st = _seed(hass)
    master = _master(hass)
    _Host(monkeypatch, {"enable": {"ok": False, "reason": "enable_failed"}})
    resp = await GAEthernetSettingsView().post(_Req(hass, {"enable_ethernet": True}, master))
    assert resp.status == 502
    assert "ethernet" not in st["consents"]


# ─── input ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("bad", [{}, {"enable_ethernet": "false"}, {"enable_ethernet": 0}, [], None])
async def test_the_body_must_carry_a_real_boolean(hass, monkeypatch, bad):
    _seed(hass)
    master = _master(hass)
    host = _Host(monkeypatch, {"withdraw": ANSWERS["withdraw_ok"], "enable": {"ok": True}})
    resp = await GAEthernetSettingsView().post(_Req(hass, bad, master))
    assert resp.status == 400 and host.calls == []


async def test_fixtures_have_the_keys_the_route_reads():
    for name, ans in ANSWERS.items():
        assert {"ok", "can_withdraw", "reason", "enabled"} <= set(ans), name
    assert {a["reason"] for a in ANSWERS.values()} >= {
        "ok", "already_off", "no_lte", "no_alternative_uplink", "forced",
        "uplink_lost_after_disable",
    }
