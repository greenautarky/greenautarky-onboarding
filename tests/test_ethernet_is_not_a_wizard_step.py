"""Ethernet is not a wizard step any more (Odoo #2262, BOSv1.6.2-rc3 gate F6).

Owner decision 2026-12-04/08: Ethernet is OFF after provisioning; only the
fleet-manager switches it on, per device. Replaces
``test_ethernet_consent_records_the_choice.py`` (the choice no longer exists).

On rc2 the step's toggle was ON by default and ``POST /ethernet`` answered 500
because ``ga-manage-ethernet`` does not exist in the Core container. The
subject here is the REAL view, with the REAL ``subprocess`` raising exactly what
the Core container raises (FileNotFoundError) -- the subprocess is never stubbed
to succeed.
"""
from __future__ import annotations

import subprocess
from typing import Any

import pytest

from greenautarky_site.consent import (
    async_check_and_create_issues,
    get_outdated_consents,
)
from greenautarky_site.const import CONSENT_TYPES, DOMAIN
from greenautarky_site.onboarding.wizard import (
    GAOnboardingCompleteView,
    GAOnboardingEthernetView,
)

pytestmark = pytest.mark.usefixtures("pin_not_under_test")


class _FakeStore:
    async def async_save(self, data: dict[str, Any]) -> None:
        pass


class _FakeRequest(dict):
    def __init__(self, hass, body=None) -> None:
        super().__init__()
        self.app = {"hass": hass}
        self._body = body or {}

    async def json(self) -> dict[str, Any]:
        return self._body


@pytest.fixture
def seeded(hass, monkeypatch):
    st: dict[str, Any] = {"completed": False, "steps_done": [], "consents": {}}
    hass.data[DOMAIN] = {"store": _FakeStore(), "state": st}
    calls: list[Any] = []

    def _core_container(*args, **kwargs):  # what Core really does: no such binary
        calls.append(args)
        raise FileNotFoundError(2, "No such file or directory", "ga-manage-ethernet")

    monkeypatch.setattr(subprocess, "run", _core_container)
    st["_calls"] = calls
    return st


@pytest.mark.parametrize("body", [{"enable_ethernet": True}, {"enable_ethernet": False}, {}])
async def test_the_endpoint_never_answers_500_and_never_shells_out(hass, seeded, body):
    resp = await GAOnboardingEthernetView().post(_FakeRequest(hass, body))
    assert resp.status == 200, f"{resp.status}: {resp.text}"
    assert seeded["_calls"] == [], "the wizard must not touch the NIC"


@pytest.mark.parametrize("body", [{"enable_ethernet": True}, {}])
async def test_the_endpoint_records_no_consent_and_no_step(hass, seeded, body):
    await GAOnboardingEthernetView().post(_FakeRequest(hass, body))
    assert "ethernet" not in seeded["consents"]
    assert "ethernet" not in seeded["steps_done"]


def test_ethernet_is_not_a_versioned_consent():
    assert "ethernet" not in CONSENT_TYPES


async def test_a_fresh_completed_device_gets_no_ethernet_repair_issue(hass):
    """Without an ethernet consent record (no step any more) the device must not
    raise 'Ethernet-Nutzung: Zustimmung erforderlich' after its first restart."""
    from homeassistant.helpers import issue_registry as ir

    state = {"completed": True, "steps_done": ["gdpr", "account"],
             "consents": {"gdpr": {"version": CONSENT_TYPES["gdpr"]}}}
    assert get_outdated_consents(state) == {}
    async_check_and_create_issues(hass, state)
    assert ir.async_get(hass).async_get_issue(DOMAIN, "consent_outdated_ethernet") is None


async def test_a_stale_ethernet_repair_issue_is_removed_on_check(hass):
    """Devices that already carry the persisted issue lose it."""
    from homeassistant.helpers import issue_registry as ir

    ir.async_create_issue(
        hass, DOMAIN, "consent_outdated_ethernet", is_fixable=True,
        severity=ir.IssueSeverity.WARNING, translation_key="consent_outdated_ethernet")
    async_check_and_create_issues(hass, {"consents": {}})
    assert ir.async_get(hass).async_get_issue(DOMAIN, "consent_outdated_ethernet") is None


@pytest.mark.parametrize("legacy", [
    {"version": 1, "accepted_at": "2026-10-01T00:00:00+00:00"},          # < 2.12.3
    {"version": 1, "accepted_at": "2026-11-01T00:00:00+00:00", "value": True},
    {"version": 1, "accepted_at": "2026-11-01T00:00:00+00:00", "value": False},
    {"version": 0},
])
async def test_a_stored_legacy_ethernet_consent_does_not_break_anything(hass, seeded, legacy):
    seeded["consents"] = {
        "gdpr": {"version": CONSENT_TYPES["gdpr"], "accepted_at": "x"},
        "ethernet": legacy,
    }
    seeded["steps_done"] = ["gdpr", "account", "ethernet"]
    assert get_outdated_consents(seeded) == {}
    async_check_and_create_issues(hass, seeded)
    # The old record is left exactly as it was (history, not state we may drop).
    assert seeded["consents"]["ethernet"] == legacy
    assert (await GAOnboardingEthernetView().post(_FakeRequest(hass, {}))).status == 200
    assert seeded["consents"]["ethernet"] == legacy


async def test_complete_needs_no_ethernet_consent(hass, seeded, monkeypatch):
    from greenautarky_site.onboarding import wizard as w

    seeded["steps_done"] = ["gdpr", "account"]
    seeded["consents"] = {"gdpr": {"version": CONSENT_TYPES["gdpr"]}}
    monkeypatch.setattr(w.frontend, "async_remove_panel", lambda *a, **k: None)
    resp = await GAOnboardingCompleteView().post(_FakeRequest(hass))
    assert resp.status == 200, resp.text
    assert seeded["completed"] is True
