"""Every PIN reset leaves an audit line, and a success tells the residents (2.17.3).

The PIN-only reset is re-enabled with F3a (Odoo #1895) accepted as risk until
the device-key confirmation (Odoo #1915). Two safeguards come with it:

* one audit line per attempt, success AND refusal: user id, time, outcome, source
  address - never the PIN, a password or an attacker-typed username;
* a persistent notification for the residents after every successful reset.

Real views, Home Assistant's real auth provider, the real persistent_notification
store. Only the HTTP request object is a stand-in (as in test_password_reset_views).
"""

from __future__ import annotations

import logging
import re

import pytest
from test_password_reset_views import (
    NEW_PW,
    PIN,
    _by_name,
    _FakeRequest,
    _reset,
)
from test_password_reset_views import household as _household_fixture

from greenautarky_site.onboarding.password_reset import (
    GAPasswordResetUsersView,
    GAPasswordResetView,
)

# Re-exported under the fixture's own name so pytest finds it in this module.
household = _household_fixture

LOGGER = "greenautarky_site.onboarding.password_reset"
AUDIT = re.compile(r"^GA-AUDIT password_reset (.*)$")


def _audit_lines(caplog) -> list[dict[str, str]]:
    out = []
    for rec in caplog.records:
        if rec.name != LOGGER:
            continue
        m = AUDIT.match(rec.getMessage())
        if m:
            out.append(dict(kv.split("=", 1) for kv in m.group(1).split(" ")))
    return out


class _Req(_FakeRequest):
    def __init__(self, hass, body, remote="192.0.2.7"):
        super().__init__(hass, body)
        self.remote = remote


def _notifications(hass) -> dict:
    from homeassistant.components import persistent_notification as pn

    return dict(pn._async_get_or_create_notifications(hass))


async def test_a_success_writes_one_audit_line_without_secrets(hass, household, caplog):
    caplog.set_level(logging.DEBUG)
    anna = await _by_name(hass, "Anna")
    resp = await GAPasswordResetView().post(
        _Req(hass, {"pin": PIN, "username": "anna@example.org", "new_password": NEW_PW})
    )
    assert resp.status == 200
    lines = _audit_lines(caplog)
    assert len(lines) == 1, lines
    line = lines[0]
    assert line["action"] == "reset" and line["outcome"] == "ok"
    assert line["user_id"] == anna.id
    assert line["source"] == "192.0.2.7"
    assert re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", line["time"])
    everything = "\n".join(r.getMessage() for r in caplog.records)
    assert PIN not in everything and NEW_PW not in everything
    assert "anna@example.org" not in "\n".join(
        r.getMessage() for r in caplog.records if r.getMessage().startswith("GA-AUDIT")
    )


@pytest.mark.parametrize(
    ("case", "outcome"),
    [
        ("wrong_pin", "refused_wrong_pin"),
        ("unknown_user", "refused_unknown_user"),
        ("admin", "refused_unknown_user"),
        ("missing_fields", "refused_bad_request"),
        ("no_pin_file", "refused_no_pin"),
    ],
)
async def test_every_refused_reset_writes_an_audit_line(hass, household, caplog, case, outcome):
    from pathlib import Path

    from pytest_homeassistant_custom_component.common import get_test_config_dir

    from greenautarky_site.const import PIN_FILE

    caplog.set_level(logging.DEBUG)
    body = {"pin": PIN, "username": "anna@example.org", "new_password": NEW_PW}
    if case == "wrong_pin":
        body["pin"] = "654321"
    elif case == "unknown_user":
        body["username"] = "nobody@evil.invalid"
    elif case == "admin":
        body["username"] = "ga-admin"
    elif case == "missing_fields":
        body["new_password"] = ""
    elif case == "no_pin_file":
        (Path(get_test_config_dir()) / PIN_FILE).unlink()
    resp = await GAPasswordResetView().post(_Req(hass, body))
    assert resp.status != 200
    lines = _audit_lines(caplog)
    assert len(lines) == 1, lines
    assert lines[0]["action"] == "reset" and lines[0]["outcome"] == outcome
    assert lines[0]["source"] == "192.0.2.7"
    text = "\n".join(r.getMessage() for r in caplog.records)
    for secret in (body["pin"], NEW_PW, "nobody@evil.invalid"):
        if secret:
            assert secret not in text, secret
    assert not _notifications(hass), "a refused reset must not notify"


async def test_a_locked_attempt_is_audited_too(hass, household, caplog):
    caplog.set_level(logging.DEBUG)
    for pin in ("000000", "000001"):
        await GAPasswordResetUsersView().post(_Req(hass, {"pin": pin}))
    caplog.clear()
    resp = await GAPasswordResetView().post(
        _Req(hass, {"pin": PIN, "username": "anna@example.org", "new_password": NEW_PW})
    )
    assert resp.status == 429
    lines = _audit_lines(caplog)
    assert [(ln["action"], ln["outcome"]) for ln in lines] == [("reset", "refused_locked")]


async def test_the_user_listing_is_audited(hass, household, caplog):
    caplog.set_level(logging.DEBUG)
    assert (await GAPasswordResetUsersView().post(_Req(hass, {"pin": "000000"}))).status == 401
    lines = _audit_lines(caplog)
    assert [(ln["action"], ln["outcome"]) for ln in lines] == [("users", "refused_wrong_pin")]


async def test_a_source_that_is_unknown_is_written_as_dash(hass, household, caplog):
    caplog.set_level(logging.DEBUG)
    await _reset(hass, "anna@example.org", pin="654321")  # the stand-in request has no .remote
    assert _audit_lines(caplog)[0]["source"] == "-"


async def test_a_success_notifies_the_residents(hass, household):
    assert not _notifications(hass)
    assert (await _reset(hass, "anna@example.org")).status == 200
    notes = _notifications(hass)
    assert len(notes) == 1, notes
    note = next(iter(notes.values()))
    assert "Your password was reset on " in note["message"]
    assert "If this was not you, contact support." in note["message"]
    assert re.search(r"\d{4}-\d\d-\d\d \d\d:\d\d", note["message"]), note["message"]
    assert NEW_PW not in note["message"] and PIN not in note["message"]


async def test_two_resets_leave_two_notifications(hass, household):
    """A second reset must not overwrite the first notice - both are evidence."""
    assert (await _reset(hass, "anna@example.org", password="first-pass-123")).status == 200
    assert (await _reset(hass, "anna@example.org", password="second-pass-123")).status == 200
    assert len(_notifications(hass)) == 2


async def test_the_user_listing_success_is_audited(hass, household, caplog):
    caplog.set_level(logging.DEBUG)
    assert (await GAPasswordResetUsersView().post(_Req(hass, {"pin": PIN}))).status == 200
    assert [(ln["action"], ln["outcome"]) for ln in _audit_lines(caplog)] == [("users", "ok")]


async def test_a_locked_listing_is_audited(hass, household, caplog):
    caplog.set_level(logging.DEBUG)
    for pin in ("000000", "000001"):
        await GAPasswordResetUsersView().post(_Req(hass, {"pin": pin}))
    caplog.clear()
    assert (await GAPasswordResetUsersView().post(_Req(hass, {"pin": PIN}))).status == 429
    assert [(ln["action"], ln["outcome"]) for ln in _audit_lines(caplog)] == [("users", "refused_locked")]


async def test_a_listing_without_a_pin_file_is_audited(hass, household, caplog):
    from pathlib import Path

    from pytest_homeassistant_custom_component.common import get_test_config_dir

    from greenautarky_site.const import PIN_FILE

    caplog.set_level(logging.DEBUG)
    (Path(get_test_config_dir()) / PIN_FILE).unlink()
    assert (await GAPasswordResetUsersView().post(_Req(hass, {"pin": PIN}))).status == 404
    assert [(ln["action"], ln["outcome"]) for ln in _audit_lines(caplog)] == [("users", "refused_no_pin")]


async def test_a_vanished_auth_user_is_audited_with_its_id(hass, household, caplog, monkeypatch):
    from homeassistant.auth.providers.homeassistant import InvalidUser

    provider, _ = household

    async def _gone(*_a, **_k):
        raise InvalidUser

    monkeypatch.setattr(provider, "async_change_password", _gone)
    caplog.set_level(logging.DEBUG)
    anna = await _by_name(hass, "Anna")
    assert (await _reset(hass, "anna@example.org")).status == 404
    line = _audit_lines(caplog)[0]
    assert (line["outcome"], line["user_id"]) == ("refused_unknown_user", anna.id)


async def test_a_failing_notification_does_not_undo_the_reset(hass, household, monkeypatch):
    from greenautarky_site.onboarding import password_reset

    def _boom(*_a, **_k):
        raise RuntimeError("notify down")

    monkeypatch.setattr(password_reset.persistent_notification, "async_create", _boom)
    provider, _ = household
    assert (await _reset(hass, "anna@example.org")).status == 200
    await provider.async_validate_login("anna@example.org", NEW_PW)


async def test_a_failing_state_save_still_leaves_audit_and_notice(hass, household, caplog):
    caplog.set_level(logging.DEBUG)
    _ = household
    store = hass.data["greenautarky_site"]["store"]

    async def _fail(_data):
        raise OSError("disk full")

    store.async_save = _fail
    with pytest.raises(OSError):
        await _reset(hass, "anna@example.org")
    assert [ln["outcome"] for ln in _audit_lines(caplog)] == ["ok"]
    assert len(_notifications(hass)) == 1


def test_a_source_with_a_trailing_newline_is_not_accepted():
    from greenautarky_site.onboarding.password_reset import _SOURCE_OK

    assert _SOURCE_OK.fullmatch("192.0.2.7")
    assert not _SOURCE_OK.fullmatch("192.0.2.7\n")


async def test_no_log_line_names_the_typed_username_or_the_display_name(hass, household, caplog):
    """The success path used to log the username and the user's name at INFO."""
    caplog.set_level(logging.DEBUG)
    assert (await _reset(hass, "anna@example.org")).status == 200
    ours = [r for r in caplog.records if r.name.startswith("greenautarky_site")]
    assert ours, "no greenautarky_site log record captured - the check would be vacuous"
    for rec in ours:  # Home Assistant's own debug store-writes are not ours
        msg = rec.getMessage()
        assert "anna@example.org" not in msg, msg
        assert "Anna" not in msg, msg


async def test_a_failing_session_revoke_still_leaves_audit_and_notice(hass, household, caplog, monkeypatch):
    from greenautarky_site.onboarding import password_reset

    def _boom(*_a, **_k):
        raise RuntimeError("revoke down")

    monkeypatch.setattr(password_reset, "_revoke_refresh_tokens", _boom)
    caplog.set_level(logging.DEBUG)
    with pytest.raises(RuntimeError):
        await _reset(hass, "anna@example.org")
    assert [ln["outcome"] for ln in _audit_lines(caplog)] == ["ok"]
    assert len(_notifications(hass)) == 1


@pytest.mark.parametrize("view", ["users", "reset"])
async def test_a_parallel_burst_of_wrong_pins_cannot_pass_the_lock(hass, household, monkeypatch, view):
    """Lock check -> verify -> increment must be one step: ten concurrent wrong
    PINs may get at most the two free tries (the second arms the lock) verified."""
    import asyncio

    from greenautarky_site.onboarding import password_reset

    verified = 0
    real = password_reset._verify_pw_reset_pin

    def _counting(*a, **k):
        nonlocal verified
        verified += 1
        return real(*a, **k)

    monkeypatch.setattr(password_reset, "_verify_pw_reset_pin", _counting)

    class _SlowReq(_Req):
        async def json(self):
            await asyncio.sleep(0)  # a real request body arrives later
            return self._body

    body = {"pin": "000000", "username": "anna@example.org", "new_password": NEW_PW}
    cls = GAPasswordResetUsersView if view == "users" else GAPasswordResetView
    resps = await asyncio.gather(*[cls().post(_SlowReq(hass, dict(body))) for _ in range(10)])
    assert sorted({r.status for r in resps}) == [401, 429]
    assert verified <= 2, f"{verified} wrong PINs were verified before the lock held"
