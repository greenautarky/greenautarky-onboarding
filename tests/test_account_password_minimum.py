"""The minimum password length holds for every password the server SETS.

Household members already needed SUB_USER_MIN_PASSWORD_LEN characters; the
wizard's account and the PIN password reset use the same constant. A password
that already exists is never re-judged: the account step still adopts it.
"""
from __future__ import annotations

import json

import pytest
from homeassistant.auth.const import GROUP_ID_USER
from test_account_replacement import (  # noqa: F401  (fixtures by name)
    THE_USUAL,
    _auth,
    _post,
    _users,
    run,
)
from test_password_reset_views import OLD_PW, _json, _reset, household  # noqa: F401

from greenautarky_site.const import SUB_USER_MIN_PASSWORD_LEN
from greenautarky_site.onboarding.wizard import RUN_ACCOUNT_KEY

SHORT = "a" * (SUB_USER_MIN_PASSWORD_LEN - 1)
JUST_ENOUGH = "a" * SUB_USER_MIN_PASSWORD_LEN


def _provider(hass):
    return next(p for p in hass.auth.auth_providers if p.type == "homeassistant")


async def _login_ok(hass, username, secret):
    await _provider(hass).async_validate_login(username, secret)


async def test_a_short_password_creates_nothing(hass, run):  # noqa: F811
    await _auth(hass)

    resp = await _post(hass, "one@example.invalid", "One", secret=SHORT)

    assert resp.status == 400
    message = json.loads(resp.body)["message"]
    assert "mindestens 8 Zeichen" in message
    assert _users(hass, "One") == []
    assert not [u for u in _provider(hass).data.users if u["username"] == "one@example.invalid"]
    assert "account" not in run["steps_done"]


async def test_the_minimum_itself_is_accepted(hass, run):  # noqa: F811
    await _auth(hass)
    assert (await _post(hass, "one@example.invalid", "One", secret=JUST_ENOUGH)).status == 200


def test_the_message_exists_in_both_languages():
    from greenautarky_site.onboarding.messages import msg

    assert msg("password_too_short", "de", min=8).startswith("Das Passwort")
    assert msg("password_too_short", "en", min=8) == "The password must have at least 8 characters."


async def test_an_existing_short_password_is_still_adopted(hass, run):  # noqa: F811
    """An account made before the minimum: same address, same password."""
    await _auth(hass)
    user = await hass.auth.async_create_user("One", group_ids=[GROUP_ID_USER])
    await _provider(hass).async_initialize()
    await _provider(hass).async_add_auth("one@example.invalid", SHORT)
    cred = await _provider(hass).async_get_or_create_credentials(
        {"username": "one@example.invalid"}
    )
    await hass.auth.async_link_user(user, cred)

    resp = await _post(hass, "one@example.invalid", "One", secret=SHORT)

    assert resp.status == 200
    assert len(_users(hass, "One")) == 1


@pytest.mark.parametrize("address", ["one@example.invalid", "two@example.invalid"])
async def test_a_short_replacement_deletes_nothing(hass, run, address):  # noqa: F811
    """Replace (same or another address) sets a password: refuse BEFORE deleting."""
    await _auth(hass)
    assert (await _post(hass, "one@example.invalid", "One")).status == 200
    old = run[RUN_ACCOUNT_KEY]

    resp = await _post(hass, address, "One", secret=SHORT, replace=True)

    assert resp.status == 400
    assert run[RUN_ACCOUNT_KEY] == old and len(_users(hass, "One")) == 1
    await _login_ok(hass, "one@example.invalid", THE_USUAL)


async def test_a_short_reset_password_changes_nothing(hass, household):  # noqa: F811
    resp = await _reset(hass, "anna@example.org", password=SHORT)

    assert resp.status == 400
    assert "mindestens 8 Zeichen" in _json(resp)["error"]
    await _login_ok(hass, "anna@example.org", OLD_PW)


async def test_the_reset_accepts_the_minimum(hass, household):  # noqa: F811
    assert (await _reset(hass, "anna@example.org", password=JUST_ENOUGH)).status == 200
    await _login_ok(hass, "anna@example.org", JUST_ENOUGH)


async def test_a_wrong_pin_is_answered_before_the_length(hass, household):  # noqa: F811
    """The PIN attempt is counted whatever the new password looks like."""
    _, state = household
    resp = await _reset(hass, "anna@example.org", pin="000000", password=SHORT)

    assert resp.status == 401
    assert state["pw_reset_pin_attempts"] == 1
