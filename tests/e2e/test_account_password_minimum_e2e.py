"""E2E (Playwright) - the minimum password length as the resident meets it.

Server and page ask for the same minimum, 8 characters, when a password is SET:
in the setup wizard (new account) and on the PIN password reset page. Signing
in with an older, shorter password keeps working.

Runs against a REAL, throwaway Home Assistant Core on localhost
(``local_core/launcher.py``), one per test; no device. Every account, password
and PIN is generated here and never printed.

The page itself already refuses a short password, so it would hide a server
that does not. The ``server_refuses`` tests therefore let the resident fill in
a valid password and shorten it in the page's own request on its way out; what
the server answers, and what the page then shows, is real.

    GA_E2E_HASS=/path/to/hass-venv/bin/hass [GA_E2E_SHOTS=/dir] \
    [GA_E2E_SITE=/other/src/greenautarky_site] \
    pytest tests/e2e/test_account_password_minimum_e2e.py -m local_core \
        -o addopts="" --confcutdir=tests/e2e

The tier needs pytest, pytest-asyncio, aiohttp and playwright, not the HA test
harness of ``tests/conftest.py`` (hence ``--confcutdir``). ``GA_REQUIRE_LOCAL_CORE=1``
(CI) turns every missing requirement into a failure instead of a skip.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import socket
from pathlib import Path

import pytest

REQUIRED = bool(os.environ.get("GA_REQUIRE_LOCAL_CORE"))

if REQUIRED:
    import playwright.async_api as playwright_async
else:
    playwright_async = pytest.importorskip(
        "playwright.async_api", reason="playwright not installed"
    )

from .local_core.launcher import LocalCore  # noqa: E402

pytestmark = [pytest.mark.local_core, pytest.mark.asyncio]

expect = playwright_async.expect

HASS = os.environ.get("GA_E2E_HASS", "")
SHOTS = os.environ.get("GA_E2E_SHOTS", "")
SITE = os.environ.get("GA_E2E_SITE", "")  # default: this repo's src/

# What the resident reads. Pinned here, never taken from the code under test.
SERVER_MESSAGE = "Das Passwort muss mindestens 8 Zeichen lang sein."
RESET_PAGE_MESSAGE = "Mindestens 8 Zeichen erforderlich."
WIZARD_RULE = re.compile(r"8 Zeichen")


class Secret(str):
    """A generated credential that stays out of tracebacks."""

    def __repr__(self) -> str:
        return "'<redacted>'"


def _password(length: int) -> Secret:
    # Upper, lower, digit and symbol, so that only the LENGTH can refuse it.
    return Secret(("Aa7!" + secrets.token_hex(8))[:length])


def _address() -> str:
    return f"resident-{secrets.token_hex(4)}@example.invalid"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def start_core(tmp_path):
    if not HASS:
        reason = "GA_E2E_HASS (a hass executable) not set: no local Core to test against"
        if REQUIRED:
            pytest.fail(reason)
        pytest.skip(reason)
    cores: list[LocalCore] = []

    async def start(**prepare) -> tuple[LocalCore, Secret]:
        pin = Secret(f"{secrets.randbelow(10**6):06d}")
        core = LocalCore(HASS, None, tmp_path / "config", _free_port(),
                         Path(SITE).resolve() if SITE else None)
        core.prepare(onboarding_pin=pin, **prepare)
        cores.append(core)
        await asyncio.to_thread(core.start)  # it runs its own loop
        return core, pin

    yield start
    for core in cores:
        core.stop()


@pytest.fixture
async def page():
    async with playwright_async.async_playwright() as pw:
        browser = await pw.chromium.launch()
        try:
            context = await browser.new_context(
                locale="de-DE", viewport={"width": 412, "height": 915})
            yield await context.new_page()
        finally:
            await browser.close()


async def _shot(page, name: str, focus=None) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        if focus is not None:
            await focus.scroll_into_view_if_needed()
        await page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


async def _accounts(core: LocalCore) -> int:
    [users] = await core.admin_call({"type": "config/auth/list"})
    return len(users)


async def _shorten_on_the_way_out(page, path: str, field: str, short: Secret) -> list:
    """Replace ``field`` in the page's own POST to ``path``. Returns the statuses."""
    answers: list[int] = []

    async def rewrite(route) -> None:
        body = json.loads(route.request.post_data)
        body[field] = str(short)
        response = await route.fetch(post_data=json.dumps(body))
        answers.append(response.status)
        await route.fulfill(response=response)

    await page.route(f"**{path}", rewrite)
    return answers


async def _server_refused(page, answers: list) -> None:
    for _ in range(300):
        if answers:
            break
        await page.wait_for_timeout(100)
    assert answers == [400], f"server answered {answers} to a 7 character password"


# -- the setup wizard ---------------------------------------------------------
async def _to_account_step(page, core: LocalCore, pin: Secret) -> None:
    """From the device's start address, as the resident, to the account step."""
    await page.goto(core.url + "/")
    await page.locator("ha-button").filter(
        has_text=re.compile("einrichten", re.I)).first.click(timeout=60_000)
    await page.locator("ga-setup-pin input").first.focus()
    await page.keyboard.type(pin, delay=50)
    await page.locator("ga-setup-gdpr input[type=checkbox]").first.check(timeout=30_000)
    await page.locator("ga-setup-gdpr ha-button").filter(
        has_text=re.compile("weiter", re.I)).first.click()
    await page.locator("ga-setup-create-user input[type=password]").first.wait_for()


async def _fill_account(page, address: str, password: Secret) -> None:
    step = page.locator("ga-setup-create-user")
    await step.locator(
        "input:not([type=password]):not([type=checkbox])").first.fill(address)
    for field in await step.locator("input[type=password]").all():
        await field.fill(password)


def _submit(page):
    return page.locator("ga-setup-create-user .footer ha-button")


async def test_wizard_refuses_7_characters_and_accepts_8(start_core, page):
    core, pin = await start_core(wizard_done=False)
    before = await _accounts(core)
    address, short, enough = _address(), _password(7), _password(8)
    sent: list[str] = []
    page.on("request", lambda r: sent.append(r.url)
            if r.url.endswith("/create_user") else None)

    await _to_account_step(page, core, pin)
    await _fill_account(page, address, short)
    rule = page.locator("ga-setup-create-user .password-rules li").filter(
        has_text=WIZARD_RULE)
    await expect(rule).to_be_visible()
    await expect(rule).not_to_have_class(re.compile(r"\bmet\b"))
    await expect(_submit(page)).to_have_js_property("disabled", True)
    await _shot(page, "wizard-7-page-refuses", _submit(page))
    await page.keyboard.press("Enter")
    await page.wait_for_timeout(1000)
    assert not sent, "the page sent a 7 character password"
    assert await _accounts(core) == before

    await _fill_account(page, address, enough)
    await expect(rule).to_have_class(re.compile(r"\bmet\b"))
    await _submit(page).click()
    await page.locator("ga-setup-analytics").wait_for(timeout=30_000)
    assert await _accounts(core) == before + 1
    works = await core.can_log_in(address, enough)
    assert works, "the account created with 8 characters cannot sign in"


async def test_wizard_server_refuses_7_characters_and_page_shows_why(start_core, page):
    core, pin = await start_core(wizard_done=False)
    before = await _accounts(core)
    address, short, valid = _address(), _password(7), _password(12)

    await _to_account_step(page, core, pin)
    answers = await _shorten_on_the_way_out(
        page, "/api/greenautarky_site/create_user", "password", short)
    await _fill_account(page, address, valid)
    await _submit(page).click()

    await _server_refused(page, answers)
    alert = page.locator("ga-setup-create-user ha-alert")
    await expect(alert).to_contain_text(SERVER_MESSAGE)
    await _shot(page, "wizard-7-server-refuses", alert)
    assert await _accounts(core) == before, "an account was created"
    works = await core.can_log_in(address, short)
    assert not works, "the refused password signs in"


# -- the PIN password reset page ----------------------------------------------
async def _to_new_password(page, core: LocalCore, pin: Secret, username: str) -> None:
    await page.goto(core.url + "/greenautarky-password-reset")
    await page.locator("#pin").press_sequentially(pin, delay=50)
    await page.locator("#step-password").wait_for()
    await page.locator("#user-select").select_option(username)


async def _fill_reset(page, password: Secret) -> None:
    await page.locator("#new-pw").fill(password)
    await page.locator("#confirm-pw").fill(password)


async def test_reset_page_refuses_7_characters_and_accepts_8(start_core, page):
    core, pin = await start_core()
    username, old = _address(), _password(12)
    short, enough = _password(7), _password(8)
    await core.create_resident(username, old)
    sent: list[str] = []
    page.on("request", lambda r: sent.append(r.url)
            if r.url.endswith("/password_reset") else None)

    await _to_new_password(page, core, pin, username)
    await _fill_reset(page, short)
    await expect(page.locator("#pw-error")).to_have_text(RESET_PAGE_MESSAGE)
    await expect(page.locator("#btn-reset")).to_be_disabled()
    await _shot(page, "reset-7-page-refuses")
    await page.keyboard.press("Enter")
    await page.wait_for_timeout(1000)
    assert not sent, "the page sent a 7 character password"
    old_works = await core.can_log_in(username, old)
    assert old_works

    await _fill_reset(page, enough)
    await page.locator("#btn-reset").click()
    await expect(page.locator("#step-success")).to_be_visible()
    new_works = await core.can_log_in(username, enough)
    assert new_works, "the new 8 character password cannot sign in"


async def test_reset_server_refuses_7_characters_and_page_shows_why(start_core, page):
    core, pin = await start_core()
    username, old = _address(), _password(12)
    short, valid = _password(7), _password(12)
    await core.create_resident(username, old)

    await _to_new_password(page, core, pin, username)
    answers = await _shorten_on_the_way_out(
        page, "/api/greenautarky_site/password_reset", "new_password", short)
    await _fill_reset(page, valid)
    await page.locator("#btn-reset").click()

    await _server_refused(page, answers)
    error = page.locator("#pw-error")
    await expect(error).to_have_text(SERVER_MESSAGE)
    await _shot(page, "reset-7-server-refuses")
    old_works = await core.can_log_in(username, old)
    assert old_works, "the old password no longer signs in"
    short_works = await core.can_log_in(username, short)
    assert not short_works, "the refused password signs in"


# -- an existing resident -----------------------------------------------------
async def test_existing_resident_with_a_short_password_still_signs_in(start_core, page):
    core, _pin = await start_core()
    username, old = _address(), _password(5)
    await core.create_resident(username, old)

    await page.goto(core.url + "/")
    await page.locator("input[name=username]").fill(username)
    await page.locator("input[name=password]").fill(old)
    await page.keyboard.press("Enter")
    await page.wait_for_url(lambda url: "/auth/" not in url, timeout=60_000)
    await page.locator("home-assistant-main").wait_for(state="attached", timeout=60_000)
