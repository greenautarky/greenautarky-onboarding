"""The SAME address with another password is not a dead end (Odoo #2287).

A resident whose first run was cut off (the account exists, the page never got
the answer) starts the wizard again, types the same address and - not knowing
which password the first attempt stored - another password. That used to be a
plain 401 on every attempt; the replace offer only existed for a DIFFERENT
address. Now the same address gets the same offer, under the same guard
(``_async_replaceable_run_account``): a PIN-verified run, not completed, and only
the account THIS run created.

The two abuse cases must stay refused: nobody replaces (or adopts) an existing
resident's account after the onboarding is completed, or without this browser's
PIN proof, or an account the run did not create.
"""
from __future__ import annotations

import json

from test_account_replacement import (  # noqa: F401  (fixtures by name)
    THE_USUAL,
    _auth,
    _foreign,
    _people,
    _post,
    _users,
    run,
)

from greenautarky_site.onboarding.session import clear_sessions
from greenautarky_site.onboarding.wizard import RUN_ACCOUNT_KEY

OTHER = "another-pass-123456"


async def _login_ok(hass, username, secret):
    provider = next(p for p in hass.auth.auth_providers if p.type == "homeassistant")
    await provider.async_validate_login(username, secret)


async def test_same_address_other_password_is_offered_the_replacement(hass, run):  # noqa: F811
    await _auth(hass)
    assert (await _post(hass, "one@example.invalid", "One")).status == 200

    resp = await _post(hass, "one@example.invalid", "One", secret=OTHER)

    body = json.loads(resp.body)
    assert resp.status == 409 and body["code"] == "account_exists"
    assert body["replaceable"] is True and body["hint"] == "o***@example.invalid"
    # An offer is not an action: nothing was deleted, the old password still works.
    assert len(_users(hass, "One")) == 1
    await _login_ok(hass, "one@example.invalid", THE_USUAL)


async def test_same_address_replace_request_creates_the_new_account(hass, run):  # noqa: F811
    await _auth(hass)
    await _post(hass, "one@example.invalid", "One")
    old = run[RUN_ACCOUNT_KEY]

    resp = await _post(hass, "one@example.invalid", "One", secret=OTHER, replace=True)

    assert resp.status == 200 and "auth_code" in json.loads(resp.body)
    assert len(_users(hass, "One")) == 1 and run[RUN_ACCOUNT_KEY] != old
    assert _people(hass) == ["One"], "the old Person survived or the new one is missing"
    await _login_ok(hass, "one@example.invalid", OTHER)
    assert "account" in run["steps_done"]


async def test_same_address_right_password_is_still_adopted(hass, run):  # noqa: F811
    """Must-pass: the idempotent retry is untouched."""
    await _auth(hass)
    await _post(hass, "one@example.invalid", "One")
    uid = run[RUN_ACCOUNT_KEY]
    assert (await _post(hass, "one@example.invalid", "One")).status == 200
    assert run[RUN_ACCOUNT_KEY] == uid and len(_users(hass, "One")) == 1


# ---- abuse case 1: after the onboarding is completed -----------------------
async def test_abuse_completed_onboarding_never_replaces_or_adopts(hass, run):  # noqa: F811
    await _auth(hass)
    await _post(hass, "one@example.invalid", "One")
    run["completed"] = True

    for replace in (False, True):
        resp = await _post(hass, "one@example.invalid", "One", secret=OTHER, replace=replace)
        assert resp.status in (401, 403), resp.status
        assert "auth_code" not in resp.text
    assert len(_users(hass, "One")) == 1
    await _login_ok(hass, "one@example.invalid", THE_USUAL)


async def test_abuse_completed_flag_alone_blocks_the_guard(hass, run):  # noqa: F811
    """Even if the HTTP gate were bypassed, the replace guard itself refuses."""
    from greenautarky_site.onboarding.wizard import _async_replaceable_run_account

    await _auth(hass)
    await _post(hass, "one@example.invalid", "One")
    assert await _async_replaceable_run_account(hass, run, _Req(hass)) is not None
    run["completed"] = True
    assert await _async_replaceable_run_account(hass, run, _Req(hass)) is None


class _Req:
    def __init__(self, hass) -> None:
        from greenautarky_site.onboarding.session import SESSION_COOKIE

        self.app = {"hass": hass}
        self.cookies = {SESSION_COOKIE: hass.data["_test_sid"]}


# ---- abuse case 2: without this browser's verified PIN ---------------------
async def test_abuse_without_a_verified_pin_nothing_changes(hass, run):  # noqa: F811
    await _auth(hass)
    await _post(hass, "one@example.invalid", "One")
    clear_sessions(hass)  # a reset, or a browser that never proved the PIN

    for replace in (False, True):
        resp = await _post(hass, "one@example.invalid", "One", secret=OTHER, replace=replace)
        assert resp.status in (401, 403), resp.status
        assert "auth_code" not in resp.text
    assert len(_users(hass, "One")) == 1
    await _login_ok(hass, "one@example.invalid", THE_USUAL)


async def test_abuse_an_account_this_run_did_not_create_is_not_replaceable(hass, run):  # noqa: F811
    """An existing resident's address with a guessed password: plain 401, no offer."""
    await _auth(hass)
    await _foreign(hass, "Existing", "existing@example.invalid")
    run["steps_done"].append("account")  # this run made SOME account...

    for replace in (False, True):
        resp = await _post(hass, "existing@example.invalid", "Existing", secret=OTHER, replace=replace)
        assert resp.status == 401, resp.status
        assert "auth_code" not in resp.text and "account_exists" not in resp.text
    assert len(_users(hass, "Existing")) == 1
    await _login_ok(hass, "existing@example.invalid", THE_USUAL)
