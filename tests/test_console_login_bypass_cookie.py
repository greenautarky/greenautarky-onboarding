"""The fleet-manager "Admin" button must get an admin past a pending onboarding.

Defect: `/api/ga_remote_login` planted `hassTokens` and a localStorage marker,
then went to `dest` (e.g. `/config`). While onboarding is pending the server-side
IndexView patch answers every frontend path with a 302 to the wizard unless the
request carries the `ga_bypass=1` cookie, and the localStorage marker is
invisible to the server. `/admin` set the cookie; the console login did not.

These tests run the REAL console-login view and the REAL patched IndexView in a
real http stack with a pending onboarding. Only Core's own index body is a stub
(see `_pending_instance`).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

import pytest
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_USER
from test_admin_bypass_chain import (  # noqa: F401  (fixture is used by name)
    SETUP_PATH,
    _pending_instance,
    restore_index_view,
)

from greenautarky_site import console_as, console_login
from greenautarky_site.console_login import GAConsoleLoginView
from greenautarky_site.const import DOMAIN

pytestmark = pytest.mark.usefixtures("restore_index_view")

SECRET = b"k" * 32


def _signed(*, secret=SECRET, exp_in=120, nonce=None, **extra) -> dict:
    body = {
        "nonce": nonce or f"n-{time.monotonic_ns()}",
        "exp": time.time() + exp_in,
        **extra,
    }
    raw = json.dumps(body, separators=(",", ":")).encode()
    enc = lambda b: base64.urlsafe_b64encode(b).decode().rstrip("=")  # noqa: E731
    return {"t": enc(raw), "s": enc(hmac.new(secret, raw, hashlib.sha256).digest())}


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setattr(console_login, "_read_console_secret", lambda: SECRET)
    console_login._SEEN_NONCES.clear()


async def _world(hass, hass_client_no_auth):
    """Pending onboarding, an owner, a recorded resident, the login view registered."""
    client = await _pending_instance(
        hass, hass_client_no_auth, extra_views=(GAConsoleLoginView(),)
    )
    owner = await hass.auth.async_create_user("Service", group_ids=[GROUP_ID_ADMIN])
    resident = await hass.auth.async_create_user("res", group_ids=[GROUP_ID_USER])
    assert owner.is_owner
    console_as.record_account(hass.data[DOMAIN]["state"], resident.id)
    return client


def _bypass_set(resp) -> bool:
    morsel = resp.cookies.get("ga_bypass")
    return morsel is not None and morsel.value == "1"


def _bypass_deleted(resp) -> bool:
    morsel = resp.cookies.get("ga_bypass")
    return morsel is not None and morsel.value in ("", "deleted") and (
        morsel["max-age"] == "0" or "1970" in morsel["expires"]
    )


async def test_admin_login_sets_the_cookie_and_config_is_then_not_the_wizard(
    hass, hass_client_no_auth
):
    client = await _world(hass, hass_client_no_auth)

    # Before: the pending device sends /config to the wizard.
    before = await client.get("/config", allow_redirects=False)
    assert before.status == 302 and before.headers["location"].startswith(SETUP_PATH)

    resp = await client.get(
        "/api/ga_remote_login", params=_signed(dest="/config"), allow_redirects=False
    )
    assert resp.status == 200
    assert _bypass_set(resp), "admin login did not set ga_bypass"
    cookie = resp.cookies["ga_bypass"]
    assert cookie["httponly"] and cookie["path"] == "/"
    assert cookie["samesite"].lower() == "lax" and cookie["max-age"] == "43200"
    client.session.cookie_jar.clear()

    # The follow-up request carries exactly what the browser got.
    land = await client.get(
        "/config", cookies={"ga_bypass": cookie.value}, allow_redirects=False
    )
    assert land.status == 200, (land.status, land.headers.get("location"))


async def test_the_admin_cookie_has_the_same_attributes_as_slash_admin(
    hass, hass_client_no_auth
):
    client = await _world(hass, hass_client_no_auth)
    via_admin = (await client.get("/admin", allow_redirects=False)).cookies["ga_bypass"]
    via_login = (
        await client.get("/api/ga_remote_login", params=_signed(), allow_redirects=False)
    ).cookies["ga_bypass"]
    # Only the lifetime differs: 12 h for the console login (= the JS marker).
    assert via_admin["max-age"] == "3600" and via_login["max-age"] == "43200"
    for attr in ("httponly", "path", "samesite", "secure", "domain"):
        assert via_login[attr] == via_admin[attr], attr


async def test_resident_login_deletes_the_cookie_and_the_wizard_applies(
    hass, hass_client_no_auth
):
    client = await _world(hass, hass_client_no_auth)
    resp = await client.get(
        "/api/ga_remote_login",
        params=_signed(**{"as": "resident"}),
        allow_redirects=False,
    )
    assert resp.status == 200
    assert _bypass_deleted(resp), resp.cookies
    client.session.cookie_jar.clear()
    # The browser dropped the cookie: the resident's view is the wizard.
    root = await client.get("/", allow_redirects=False)
    assert root.status == 302 and root.headers["location"].startswith(SETUP_PATH)


@pytest.mark.parametrize(
    "case", ["bad_signature", "expired", "replayed", "no_params", "refused_resident"]
)
async def test_no_cookie_on_a_refused_login(
    hass, hass_client_no_auth, case
):
    client = await _world(hass, hass_client_no_auth)
    params: dict = {}
    if case == "bad_signature":
        params = _signed(secret=b"x" * 32)
        want = 403
    elif case == "expired":
        params = _signed(exp_in=-10)
        want = 403
    elif case == "replayed":
        params = _signed(nonce="same")
        ok = await client.get("/api/ga_remote_login", params=params, allow_redirects=False)
        assert ok.status == 200 and _bypass_set(ok)
        client.session.cookie_jar.clear()
        want = 409
    elif case == "refused_resident":
        # No recorded account: the resident login is refused (409).
        hass.data[DOMAIN]["state"].pop(console_as.ACCOUNT_MARKER_KEY, None)
        params = _signed(**{"as": "resident"})
        want = 409
    else:
        want = 400
    resp = await client.get("/api/ga_remote_login", params=params, allow_redirects=False)
    assert resp.status == want, resp.status
    assert "ga_bypass" not in resp.cookies, "a refused login must not touch the cookie"
    # And nothing was granted: the pending device still answers with the wizard.
    client.session.cookie_jar.clear()
    root = await client.get("/config", allow_redirects=False)
    assert root.status == 302


def test_cookie_lifetime_equals_the_js_operator_marker():
    """The cookie must not expire before the browser marker does."""
    import re
    from pathlib import Path

    from greenautarky_site.bypass_cookie import CONSOLE_BYPASS_MAX_AGE_S

    js = (
        Path(console_login.__file__).parent / "frontend_bundle" / "ga-onboarding-redirect.js"
    ).read_text(encoding="utf-8")
    m = re.search(
        r"OPERATOR_SESSION_MS\s*=\s*(\d+)\s*\*\s*(\d+)\s*\*\s*(\d+)\s*\*\s*(\d+)", js
    )
    assert m, "OPERATOR_SESSION_MS not found in ga-onboarding-redirect.js"
    ms = 1
    for g in m.groups():
        ms *= int(g)
    assert ms == CONSOLE_BYPASS_MAX_AGE_S * 1000
