"""The account step on a flaky page, in the resident's language (Odoo #2287).

* every message the resident can see on this path is German (English on request);
* "Too many attempts" says how long to wait;
* the PIN-verified resident typing the address of THIS run's account is not
  locked out after five tries - everyone else keeps the limit;
* a consent given on a page that showed no text is refused and not recorded.
"""
from __future__ import annotations

import json

from test_account_replacement import (  # noqa: F401  (fixtures by name)
    THE_USUAL,
    _auth,
    _FakeRequest,
    _foreign,
    _users,
    run,
)

from greenautarky_site.onboarding.session import SESSION_COOKIE, clear_sessions
from greenautarky_site.onboarding.wizard import (
    GAOnboardingCreateUserView,
    GAOnboardingGDPRView,
    GAOnboardingTelemetryView,
)

OTHER = "another-pass-123456"
GERMAN_MARKERS = ("Konto", "Versuche", "PIN", "Einwilligung")


async def _create(hass, username, *, secret=THE_USUAL, lang="de", cookie=True, replace=False):
    body = {"client_id": "http://localhost:8123/", "name": "X", "username": username,
            "password": secret, "language": lang}
    if replace:
        body["replace_account"] = True
    req = _FakeRequest(hass, body)
    if cookie and hass.data.get("_test_sid"):
        req.cookies[SESSION_COOKIE] = hass.data["_test_sid"]
    return await GAOnboardingCreateUserView().post(req)


def _msg(resp):
    return json.loads(resp.body)["message"]


async def test_wrong_password_401_is_german_and_english_on_request(hass, run):  # noqa: F811
    await _auth(hass)
    await _foreign(hass, "Existing", "existing@example.invalid")
    de = await _create(hass, "existing@example.invalid", secret=OTHER)
    en = await _create(hass, "existing@example.invalid", secret=OTHER, lang="en")
    assert de.status == en.status == 401
    assert "Passwort" in _msg(de) and "password" not in _msg(de).lower()
    assert "password" in _msg(en).lower() and "Passwort" not in _msg(en)


async def test_too_many_attempts_is_german_and_says_how_long(hass, run):  # noqa: F811
    await _auth(hass)
    await _foreign(hass, "Existing", "existing@example.invalid")
    resp = None
    for _ in range(6):
        resp = await _create(hass, "existing@example.invalid", secret=OTHER)
    assert resp.status == 429
    body = json.loads(resp.body)
    assert "Zu viele Versuche" in body["message"] and "Minuten" in body["message"], body
    assert "Too many" not in body["message"] and body["retry_after"] > 0
    en = await _create(hass, "existing@example.invalid", secret=OTHER, lang="en")
    assert "Too many attempts" in _msg(en) and "minutes" in _msg(en)


async def test_the_run_account_is_not_locked_out_after_five_tries(hass, run):  # noqa: F811
    await _auth(hass)
    assert (await _create(hass, "one@example.invalid")).status == 200
    for _ in range(12):
        resp = await _create(hass, "one@example.invalid", secret=OTHER)
        assert resp.status == 409, resp.status  # the replace offer, never a 429
    # ... and the right password still gets in.
    assert (await _create(hass, "one@example.invalid")).status == 200


async def test_the_limit_still_holds_for_an_account_the_run_did_not_create(hass, run):  # noqa: F811
    """Guessing protection: a foreign account, PIN or not, is limited to 5 tries."""
    await _auth(hass)
    await _foreign(hass, "Existing", "existing@example.invalid")
    run["steps_done"].append("account")
    codes = [(await _create(hass, "existing@example.invalid", secret=OTHER)).status
             for _ in range(7)]
    assert codes == [401] * 5 + [429] * 2, codes
    assert len(_users(hass, "Existing")) == 1


async def test_without_a_verified_pin_the_run_account_gets_no_exemption(hass, run):  # noqa: F811
    await _auth(hass)
    await _create(hass, "one@example.invalid")
    clear_sessions(hass)
    for _ in range(7):
        resp = await _create(hass, "one@example.invalid", secret=OTHER, cookie=False)
        assert resp.status == 403
        body = json.loads(resp.body)
        assert body["code"] == "pin_verification_required" and "PIN" in body["message"]
        assert "auth_code" not in body
    assert len(_users(hass, "X")) == 1


async def test_a_missing_field_is_german(hass, run):  # noqa: F811
    await _auth(hass)
    resp = await _create(hass, "", secret="")
    assert resp.status == 400 and "Bitte" in _msg(resp)


# ---- consent text guard ----------------------------------------------------
class _Req(_FakeRequest):
    def __init__(self, hass, body, headers) -> None:
        super().__init__(hass, body)
        self.headers = headers
        self.cookies[SESSION_COOKIE] = hass.data["_test_sid"]


async def _gdpr(hass, shown):
    headers = {} if shown is None else {"X-GA-Text-Shown": str(shown)}
    return await GAOnboardingGDPRView().post(_Req(hass, {"accepted": True}, headers))


async def test_a_consent_on_a_blank_page_is_refused_and_not_recorded(hass, run):  # noqa: F811
    await _auth(hass)
    run["steps_done"].remove("gdpr")  # the fixture starts after the privacy step
    for shown in (0, 12, "abc"):
        resp = await _gdpr(hass, shown)
        assert resp.status == 409
        assert json.loads(resp.body)["code"] == "consent_text_not_shown"
    assert not run.get("consents", {}).get("gdpr"), "a blank-page consent was recorded"
    assert "gdpr" not in run["steps_done"]


async def test_a_consent_with_the_text_shown_is_recorded(hass, run):  # noqa: F811
    await _auth(hass)
    run["steps_done"].remove("gdpr")
    assert (await _gdpr(hass, 799)).status == 200
    assert run["consents"]["gdpr"] and "gdpr" in run["steps_done"]


async def test_an_older_page_without_the_header_still_finishes_a_running_onboarding(hass, run):  # noqa: F811
    await _auth(hass)
    assert (await _gdpr(hass, None)).status == 200


async def test_telemetry_on_a_blank_page_is_refused(hass, run):  # noqa: F811
    await _auth(hass)
    req = _Req(hass, {"error_logs": True, "metrics": True}, {"X-GA-Text-Shown": "0"})
    resp = await GAOnboardingTelemetryView().post(req)
    assert resp.status == 409 and "telemetry" not in run["steps_done"]
    ok = _Req(hass, {"error_logs": True, "metrics": True}, {"X-GA-Text-Shown": "2235"})
    assert (await GAOnboardingTelemetryView().post(ok)).status == 200
    assert "telemetry" in run["steps_done"]
