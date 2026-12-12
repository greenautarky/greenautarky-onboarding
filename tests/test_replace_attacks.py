"""Attacks and races on the replace path (Odoo #2287), written by the independent
reviewer of #103 and taken over: the run replaces only ITS OWN account, only at
the address it was asked for, never after completion, never twice at once, never
without this browser's PIN proof; the consent header is a claim of the page."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from test_account_replacement import (  # noqa: F401
    THE_USUAL,
    _auth,
    _FakeRequest,
    _foreign,
    _people,
    _post,
    _users,
    run,
)

from greenautarky_site.onboarding.session import (
    SESSION_COOKIE,
    clear_sessions,
    create_session,
)
from greenautarky_site.onboarding.wizard import (
    RUN_ACCOUNT_KEY,
    GAOnboardingCreateUserView,
    GAOnboardingGDPRView,
)

OTHER = "another-pass-123456"
THIRD = "third-pass-123456789"
BUNDLE = Path(__file__).resolve().parents[1] / "src/greenautarky_site/frontend_bundle"


def _all_users(hass):
    return [u for u in hass.auth._store._users.values() if not u.system_generated and u.name != "Service"]


async def _same(hass, pw, replace=True, name="One", sid=None, addr="one@example.invalid"):
    body = {"client_id": "http://localhost:8123/", "name": name, "username": addr,
            "password": pw, "replace_account": replace}
    req = _FakeRequest(hass, body)
    s = sid if sid is not None else hass.data.get("_test_sid")
    if s:
        req.cookies[SESSION_COOKIE] = s
    return await GAOnboardingCreateUserView().post(req)


# ---- A: racing -------------------------------------------------------------
async def test_A_two_concurrent_same_address_replaces_leave_one_working_account(hass, run):  # noqa: F811
    await _auth(hass)
    assert (await _post(hass, "one@example.invalid", "One")).status == 200
    try:
        rs = await asyncio.gather(_same(hass, OTHER), _same(hass, THIRD), return_exceptions=True)
    except Exception as e:  # pragma: no cover
        rs = [e]
    assert not any(isinstance(r, BaseException) for r in rs), rs
    users = _all_users(hass)
    # exactly one user, with a credential, that can log in with the password of a 200 answer
    assert len(users) == 1 and users[0].credentials, "orphan or credential-less account after a race"
    assert len(_people(hass)) == 1


async def test_A_completion_landing_during_a_replace_must_not_replace(hass, run):  # noqa: F811
    """The guard is checked once; `complete` can land while the delete is awaiting."""
    await _auth(hass)
    assert (await _post(hass, "one@example.invalid", "One")).status == 200
    first_user = run[RUN_ACCOUNT_KEY]
    real = hass.auth.async_remove_user

    async def remove_then_complete(user):
        run["completed"] = True          # the resident's own /complete lands here
        return await real(user)

    hass.auth.async_remove_user = remove_then_complete
    resp = await _same(hass, OTHER)
    assert run["completed"] is True
    ids = [u.id for u in _all_users(hass)]
    assert not (resp.status == 200 and first_user not in ids), \
        "after completion the account was replaced and an auth_code handed out"


# ---- A: no session / second browser ---------------------------------------
async def test_A_second_browser_without_pin_proof_changes_nothing(hass, run):  # noqa: F811
    await _auth(hass)
    await _post(hass, "one@example.invalid", "One")
    for sid in ("", "forged", create_session.__name__):
        for pw in (OTHER, THE_USUAL):
            r = await _same(hass, pw, sid=sid or "x")
            assert r.status == 403, r.status
            assert "auth_code" not in r.text
    assert len(_users(hass, "One")) == 1


async def test_A_expired_session_mid_flow_is_refused_with_a_code(hass, run):  # noqa: F811
    from greenautarky_site.onboarding import session as s
    await _auth(hass)
    await _post(hass, "one@example.invalid", "One")
    sessions = s._bucket(hass, s._SESSIONS_KEY)
    for k in list(sessions):
        sessions[k] = (0, 0)
    r = await _same(hass, OTHER)
    assert r.status == 403 and json.loads(r.body)["code"] == "pin_verification_required"


async def test_A_adopted_account_is_never_replaceable_even_with_same_address(hass, run):  # noqa: F811
    await _auth(hass)
    await _foreign(hass, "Foreign", "f@example.invalid")
    # run adopts it with the right password
    assert (await _same(hass, THE_USUAL, replace=False, name="Foreign", addr="f@example.invalid")).status == 200
    assert RUN_ACCOUNT_KEY not in run
    for rep in (False, True):
        r = await _same(hass, OTHER, replace=rep, name="Foreign", addr="f@example.invalid")
        assert r.status == 401, r.status
    assert len(_users(hass, "Foreign")) == 1


async def test_A_admin_or_owner_marked_as_run_account_is_not_replaceable(hass, run):  # noqa: F811
    await _auth(hass)
    await _post(hass, "one@example.invalid", "One")
    u = _users(hass, "One")[0]
    await hass.auth.async_update_user(u, group_ids=["system-admin"])
    r = await _same(hass, OTHER)
    assert r.status == 401, r.status
    assert len(_users(hass, "One")) == 1


async def test_A_restart_drops_sessions_and_the_old_account_is_not_exposed(hass, run):  # noqa: F811
    await _auth(hass)
    await _post(hass, "one@example.invalid", "One")
    clear_sessions(hass)
    r = await _same(hass, OTHER)
    assert r.status == 403


# ---- D --------------------------------------------------------------------
async def test_D_pin_session_guessing_on_foreign_accounts_is_limited(hass, run):  # noqa: F811
    await _auth(hass)
    await _post(hass, "one@example.invalid", "One")       # run has its own account
    await _foreign(hass, "Existing", "existing@example.invalid")
    codes = [(await _same(hass, f"guess-{i}-xxxxxxxx", replace=False, name="E", addr="existing@example.invalid")).status
             for i in range(8)]
    assert codes == [401] * 5 + [429] * 3, codes
    # even with replace=True the foreign account is untouched
    r = await _same(hass, OTHER, replace=True, name="E", addr="existing@example.invalid")
    assert r.status in (401, 429) and len(_users(hass, "Existing")) == 1


async def test_D_exemption_does_not_leak_to_unlinked_credentials(hass, run):  # noqa: F811
    await _auth(hass)
    await _post(hass, "one@example.invalid", "One")
    provider = next(p for p in hass.auth.auth_providers if p.type == "homeassistant")
    await provider.async_add_auth("ghost@example.invalid", THE_USUAL)   # credential nobody owns
    codes = [(await _same(hass, f"guess-{i}-xxxxxxxx", replace=False, name="G", addr="ghost@example.invalid")).status
             for i in range(7)]
    assert codes[:5] == [401] * 5 and codes[5:] == [429] * 2, codes


async def test_D_same_address_in_other_case_still_the_run_account(hass, run):  # noqa: F811
    await _auth(hass)
    await _post(hass, "one@example.invalid", "One")
    r = await _same(hass, OTHER, replace=False, addr="ONE@Example.Invalid")
    assert r.status == 409


# ---- C ---------------------------------------------------------------------
async def test_C_the_header_is_a_claim_any_client_can_make(hass, run):  # noqa: F811
    """Documented limit: X-GA-Text-Shown is a claim of the page, not proof of consent."""
    await _auth(hass)
    run["steps_done"].remove("gdpr")
    class Rq(_FakeRequest):
        def __init__(s, h, hdr):
            super().__init__(h, {"accepted": True})
            s.headers = hdr
            s.cookies[SESSION_COOKIE] = h.data["_test_sid"]
    for v in ("99999", "200", " 250 ", "+300", "2_00", "٢٠٠"):
        run["consents"] = {}
        r = await GAOnboardingGDPRView().post(Rq(hass, {"X-GA-Text-Shown": v}))
        assert r.status == 200, (v, r.status)       # accepted without any text ever shown
        assert run["consents"].get("gdpr")
    for v in ("199", "-1", "1e3", "", "NaN"):
        run["consents"] = {}
        r = await GAOnboardingGDPRView().post(Rq(hass, {"X-GA-Text-Shown": v}))
        assert r.status == 409, (v, r.status)


# ---- E ---------------------------------------------------------------------
def test_E_guard_has_no_injection_sinks_and_no_secret_sinks():
    js = (BUNDLE / "ga-setup-guard.js").read_text()
    for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function",
                "setAttribute(\"on", "srcdoc", "location.href", "location.assign", "location.replace",
                "sessionStorage.setItem", "document.cookie", "postMessage", "XMLHttpRequest",
                "navigator.sendBeacon", "import(", "console.log", "console.info", "console.error"):
        assert bad not in js, bad
    # nothing reads the URL (query, hash) or the PIN
    for bad in ("location.search", "location.hash", "URLSearchParams", "document.referrer", "pin_code"):
        assert bad not in js, bad


async def test_A_run_has_own_account_foreign_account_wrong_password_replace_gives_nothing(hass, run):  # noqa: F811
    await _auth(hass)
    await _post(hass, "one@example.invalid", "One")
    await _foreign(hass, "Existing", "existing@example.invalid")
    r = await _same(hass, OTHER, replace=True, name="E", addr="existing@example.invalid")
    assert r.status == 401 and "auth_code" not in r.text, (r.status, r.text[:80])
    assert len(_users(hass, "One")) == 1, "the run's own account was deleted by a request aimed at another address"
    assert len(_users(hass, "Existing")) == 1


# ---- the lock (one lock for complete / create_user / replace) -------------------
async def test_complete_cannot_land_in_the_middle_of_a_replace(hass, run):  # noqa: F811
    """The real /complete view, started while a replace is awaiting its deletes."""
    from greenautarky_site.onboarding.wizard import GAOnboardingCompleteView

    await _auth(hass)
    assert (await _post(hass, "one@example.invalid", "One")).status == 200
    run["consents"] = {"gdpr": {"version": 1, "accepted_at": "2026-12-12T10:00:00+00:00"}}
    real = hass.auth.async_remove_user
    started = asyncio.Event()

    async def slow_remove(user):
        started.set()
        await asyncio.sleep(0.05)       # the window in which /complete used to land
        return await real(user)

    hass.auth.async_remove_user = slow_remove

    async def complete():
        await started.wait()
        req = _FakeRequest(hass, {})
        req.cookies[SESSION_COOKIE] = hass.data["_test_sid"]
        return await GAOnboardingCompleteView().post(req)

    seen = {}

    async def replace_task():
        r = await _same(hass, OTHER)
        seen["completed_when_the_replace_ended"] = run.get("completed")
        return r

    replace, done = await asyncio.gather(replace_task(), complete())
    assert seen["completed_when_the_replace_ended"] is not True, "/complete ran inside the replace"
    # Serialised: the replace finished first (200 with a new account), and /complete
    # then completed a device that HAS an account - never the other way round.
    assert replace.status == 200, replace.status
    assert done.status == 200 and run["completed"] is True
    users = _all_users(hass)
    assert len(users) == 1 and users[0].credentials
    assert "account" in run["steps_done"]


async def test_two_taps_on_replace_do_not_give_a_500(hass, run):  # noqa: F811
    await _auth(hass)
    assert (await _post(hass, "one@example.invalid", "One")).status == 200
    rs = await asyncio.gather(_same(hass, OTHER), _same(hass, OTHER), return_exceptions=True)
    assert not any(isinstance(r, BaseException) for r in rs), rs
    assert all(r.status in (200, 409) for r in rs), [r.status for r in rs]
    users = _all_users(hass)
    assert len(users) == 1 and users[0].credentials


async def test_the_check_after_the_delete_refuses_when_completion_won_anyway(hass, run):  # noqa: F811
    """Belt and braces: even if completion got in some other way, nothing is handed out."""
    await _auth(hass)
    await _post(hass, "one@example.invalid", "One")
    real = hass.auth.async_remove_user

    async def remove_then_complete(user):
        run["completed"] = True
        return await real(user)

    hass.auth.async_remove_user = remove_then_complete
    resp = await _same(hass, OTHER)
    assert resp.status == 403 and "auth_code" not in resp.text


# ---- a hung call must not hold the lock forever ----------------------------------
async def test_a_hanging_store_call_times_out_with_a_german_message_and_frees_the_lock(
    hass, run, monkeypatch  # noqa: F811
):
    from greenautarky_site.onboarding import wizard as wz
    from greenautarky_site.onboarding.wizard import GAOnboardingCompleteView

    await _auth(hass)
    assert (await _post(hass, "one@example.invalid", "One")).status == 200
    run["consents"] = {"gdpr": {"version": 1, "accepted_at": "2026-12-12T10:00:00+00:00"}}
    monkeypatch.setattr(wz, "WIZARD_STEP_TIMEOUT_S", 0.05)
    real_save = run_store = hass.data["greenautarky_site"]["store"].async_save

    async def hang(data):
        await asyncio.sleep(3600)

    hass.data["greenautarky_site"]["store"].async_save = hang

    def req():
        r = _FakeRequest(hass, {})
        r.cookies[SESSION_COOKIE] = hass.data["_test_sid"]
        r.headers = {"X-GA-Lang": "de"}
        return r

    resp = await GAOnboardingCompleteView().post(req())
    body = json.loads(resp.body)
    assert resp.status == 503 and body["code"] == "step_timeout"
    assert "zu lange" in body["message"]
    assert run["completed"] is False, "an abandoned save left the device completed in memory"
    # the lock is free again: the next call is answered (here: by the same hang, again 503)
    again = await asyncio.wait_for(GAOnboardingCompleteView().post(req()), 2)
    assert again.status == 503
    # and with the store healthy again the step goes through
    hass.data["greenautarky_site"]["store"].async_save = real_save
    monkeypatch.setattr(wz, "WIZARD_STEP_TIMEOUT_S", 60)
    assert (await GAOnboardingCompleteView().post(req())).status == 200
    assert run_store is real_save


async def test_a_hanging_create_user_step_times_out_in_german(hass, run, monkeypatch):  # noqa: F811
    from greenautarky_site.onboarding import wizard as wz

    await _auth(hass)
    monkeypatch.setattr(wz, "WIZARD_STEP_TIMEOUT_S", 0.05)
    hass.data["greenautarky_site"]["store"].async_save = lambda data: asyncio.sleep(3600)
    r = await _same(hass, OTHER, replace=False, name="Two", addr="two@example.invalid")
    body = json.loads(r.body)
    assert r.status == 503 and body["code"] == "step_timeout" and "zu lange" in body["message"]
