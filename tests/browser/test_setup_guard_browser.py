"""The setup page's guard in a real browser (Odoo #2287).

Subject: the COMMITTED setup page and wizard bundle (the bytes devices run),
served from disk, with a small stateful fake of the device's wizard API. The
compiled wizard and ga-setup-guard.js are real; only the server answers are
faked (the server side has its own tests).

Cases: resume after a reload, a hung request, a consent page without text, and
a PIN session that ended in the middle of the form.
"""
from __future__ import annotations

import json
import os
import pathlib

import pytest

if os.environ.get("GA_REQUIRE_BROWSER"):
    import playwright.async_api as playwright_async
else:
    playwright_async = pytest.importorskip(
        "playwright.async_api", reason="playwright not installed"
    )

pytestmark = [pytest.mark.browser, pytest.mark.asyncio]

ORIGIN = "http://ga-device.test"
BUNDLE = (pathlib.Path(__file__).resolve().parents[2]
          / "src/greenautarky_site/frontend_bundle")
STATIC = "/greenautarky_site_static/"
HOME = '<!DOCTYPE html><html><body><p id="home">start page</p></body></html>'


def _json(status, body):
    return {"status": status, "body": json.dumps(body), "content_type": "application/json"}


class Device:
    """What the wizard API of a device answers, and what it was asked."""

    def __init__(self, **status) -> None:
        self.status = {"completed": False, "tenant_mode": True, "gdpr_accepted": False,
                       "steps_done": [], "pin_required": True, "pin_provisioned": True,
                       "pin_verified": False, **status}
        self.calls: list[tuple[str, dict]] = []
        self.hang: set[str] = set()
        self.answer: dict[str, tuple[int, dict]] = {}

    async def route(self, r):
        url = r.request.url
        path = url.replace(ORIGIN, "").split("?")[0]
        if path.startswith("/api/greenautarky_site/"):
            name = path.rsplit("/", 1)[-1]
            self.calls.append((name, dict(r.request.headers)))
            if name in self.hang:
                return  # never answered
            if name in self.answer:
                return await r.fulfill(**_json(*self.answer[name]))
            if name == "status":
                return await r.fulfill(**_json(200, self.status))
            return await r.fulfill(**_json(200, {"status": "ok"}))
        if path == "/greenautarky-setup.html":
            return await r.fulfill(body=(BUNDLE / "greenautarky-setup.html").read_text(),
                                   content_type="text/html")
        if path.startswith(STATIC):
            f = BUNDLE / path[len(STATIC):]
            if f.is_file():
                return await r.fulfill(body=f.read_bytes(), content_type="application/javascript")
            return await r.fulfill(status=404, body="")
        if path == "/":
            return await r.fulfill(body=HOME, content_type="text/html")
        return await r.fulfill(status=404, body="")

    def posted(self, name):
        return [h for n, h in self.calls if n == name]


async def _open(pw, device, *, clock=False, **ctx):
    browser = await pw.chromium.launch()
    context = await browser.new_context(viewport={"width": 390, "height": 844}, **ctx)
    page = await context.new_page()
    if clock:
        await page.clock.install()
    await page.route("**/*", device.route)
    await page.goto(f"{ORIGIN}/greenautarky-setup.html")
    await page.wait_for_selector("ha-panel-greenautarky-setup", state="attached")
    await page.wait_for_function(
        "() => customElements.get('ha-panel-greenautarky-setup') && "
        "document.querySelector('ha-panel-greenautarky-setup').localize && "
        "document.querySelector('ha-panel-greenautarky-setup').localize('ui.panel.greenautarky_setup.analytics.title')")
    return browser, page


async def _step(page):
    return await page.evaluate(
        "() => { const s = document.querySelector('ha-panel-greenautarky-setup').shadowRoot"
        ".querySelector('ga-setup-welcome,ga-setup-pin,ga-setup-gdpr,ga-setup-create-user,ga-setup-analytics');"
        " return s ? s.tagName.toLowerCase() : null; }")


async def _wait_step(page, want, timeout=5000):
    await page.wait_for_function(
        "(w) => { const s = document.querySelector('ha-panel-greenautarky-setup').shadowRoot"
        ".querySelector('ga-setup-welcome,ga-setup-pin,ga-setup-gdpr,ga-setup-create-user,ga-setup-analytics');"
        " return s && s.tagName.toLowerCase() === w; }", arg=want, timeout=timeout)


_FORM = ("() => { const e = document.querySelector('ha-panel-greenautarky-setup').shadowRoot"
         ".querySelector('ga-setup-create-user'); return e ? JSON.stringify(e._newUser) : ''; }")
_WANT = {"email": "a@example.invalid", "password": "Correct-horse-1", "password_confirm": "Correct-horse-1"}


def _same_form(raw: str) -> bool:
    """The page's own model, compared as data (its key order is not fixed)."""
    try:
        return json.loads(raw) == _WANT
    except ValueError:
        return False


async def _fill_submit(page):
    """Fill the form and submit it - only once the page really holds what was typed.

    The step re-renders while the page's own localisation settles; a fill that lands
    in that window ended with the password appended to the address and the click
    submitting nothing (seen: ~1 run in 10 on a cold browser). So: fill, READ BACK
    the page's own model, and only click when it is right; otherwise fill again.
    """
    cu = page.locator("ga-setup-create-user")
    for _ in range(6):
        await cu.locator("input:not([type=password]):not([type=checkbox])").first.fill("")
        await cu.locator("input:not([type=password]):not([type=checkbox])").first.fill("a@example.invalid")
        for i in await cu.locator("input[type=password]").all():
            await i.fill("")
            await i.fill("Correct-horse-1")
        await page.wait_for_timeout(150)
        if _same_form(await page.evaluate(_FORM)):
            break
    else:
        raise AssertionError("the form never held what was typed: " + await page.evaluate(_FORM))
    await cu.locator("ha-button, button").filter(has_text="Konto erstellen").first.click()


# ---- 1. resume ---------------------------------------------------------------
@pytest.mark.parametrize("status,want,banner", [
    ({"pin_verified": True, "steps_done": ["pin", "gdpr", "account"]}, "ga-setup-create-user", True),
    ({"pin_verified": True, "steps_done": ["pin", "gdpr"]}, "ga-setup-create-user", False),
    ({"pin_verified": True, "steps_done": ["pin"]}, "ga-setup-gdpr", False),
    ({"pin_verified": False, "steps_done": ["pin", "gdpr", "account"]}, "ga-setup-welcome", False),
    ({"pin_verified": True, "steps_done": ["pin", "gdpr", "account"], "completed": True},
     "ga-setup-welcome", False),
    ({}, "ga-setup-welcome", False),
])
async def test_a_reload_resumes_from_the_servers_state(status, want, banner):
    device = Device(**status)
    async with playwright_async.async_playwright() as pw:
        browser, page = await _open(pw, device)
        await page.wait_for_timeout(1500)
        got = await _step(page)
        text = await page.evaluate("() => document.body.innerText")
        await browser.close()
    assert got == want, f"resumed to {got}, wanted {want}"
    assert ("bereits angelegt" in text) == banner, text


# ---- 2. timeout ----------------------------------------------------------------
async def test_a_hung_request_becomes_a_german_message_with_a_retry_button():
    device = Device(pin_verified=True, steps_done=["pin", "gdpr"])
    device.hang.add("create_user")
    async with playwright_async.async_playwright() as pw:
        browser, page = await _open(pw, device, clock=True)
        for _ in range(40):  # the resume is a timer plus a request: advance the clock in steps
            await page.clock.run_for(500)
            await page.wait_for_timeout(100)
            if await _step(page) == "ga-setup-create-user":
                break
        assert await _step(page) == "ga-setup-create-user"
        await _fill_submit(page)
        await page.wait_for_timeout(300)
        await page.clock.run_for(5000)
        assert await page.locator("#ga-guard-slow").count() == 0, "message shown too early"
        await page.clock.run_for(30000)
        slow = page.locator("#ga-guard-slow")
        assert await slow.count() == 1, "no message after 30 s of a spinner"
        text = await slow.inner_text()
        assert "dauert ungewöhnlich lange" in text and "Erneut versuchen" in text
        await slow.locator("button").click()  # a reload: back to the account step
        await page.clock.run_for(3000)
        await browser.close()


async def test_no_message_while_nothing_is_loading():
    device = Device()
    async with playwright_async.async_playwright() as pw:
        browser, page = await _open(pw, device, clock=True)
        await page.clock.run_for(120000)
        assert await page.locator("#ga-guard-slow").count() == 0
        await browser.close()


# ---- 3. no text, no consent --------------------------------------------------------
async def _to_gdpr(page):
    await page.evaluate("() => { const p = document.querySelector('ha-panel-greenautarky-setup');"
                        " p._goForward('gdpr'); return p.updateComplete; }")
    await _wait_step(page, "ga-setup-gdpr")


async def test_a_consent_page_without_text_cannot_be_agreed_to():
    device = Device()
    async with playwright_async.async_playwright() as pw:
        browser, page = await _open(pw, device)
        await _to_gdpr(page)
        # The reported failure: localize is the empty function. The repair is
        # broken too, so the page stays blank.
        await page.evaluate("() => { const p = document.querySelector('ha-panel-greenautarky-setup');"
                            " p._rebuildLocalize = async () => {}; p.localize = () => ''; return p.updateComplete; }")
        await page.wait_for_selector("#ga-guard-notext", timeout=6000)
        assert "nicht angezeigt" in await page.locator("#ga-guard-notext").inner_text()
        inert = await page.evaluate(
            "() => document.querySelector('ha-panel-greenautarky-setup').shadowRoot"
            ".querySelector('ga-setup-gdpr').inert")
        assert inert is True
        await page.wait_for_timeout(500)
        assert device.posted("gdpr") == [], "a consent was sent from a blank page"
        await browser.close()


async def test_a_blank_consent_page_repairs_itself_when_the_text_comes_back():
    device = Device()
    async with playwright_async.async_playwright() as pw:
        browser, page = await _open(pw, device)
        await _to_gdpr(page)
        await page.evaluate("() => { const p = document.querySelector('ha-panel-greenautarky-setup');"
                            " p.localize = () => ''; return p.updateComplete; }")
        await page.wait_for_selector("#ga-guard-notext", timeout=6000)  # the blank was noticed
        # _rebuildLocalize is intact here: the guard calls it and the text returns.
        await page.wait_for_function("() => !document.getElementById('ga-guard-notext')", timeout=8000)
        inert = await page.evaluate(
            "() => document.querySelector('ha-panel-greenautarky-setup').shadowRoot"
            ".querySelector('ga-setup-gdpr').inert")
        assert not inert
        shown = await page.evaluate(
            "() => { let n = 0; const w = (x) => { if (x.nodeType === 3) n += x.textContent.trim().length;"
            " else if (x.nodeType === 1 && !['STYLE', 'SCRIPT'].includes(x.tagName)) {"
            " if (x.shadowRoot) w(x.shadowRoot); x.childNodes.forEach(w); } else if (x.nodeType === 11) x.childNodes.forEach(w); };"
            " w(document.querySelector('ha-panel-greenautarky-setup').shadowRoot.querySelector('ga-setup-gdpr')); return n; }")
        assert shown > 200, f"the consent text did not come back ({shown} characters)"
        await browser.close()


async def test_the_consent_post_carries_how_much_text_was_shown():
    device = Device()
    async with playwright_async.async_playwright() as pw:
        browser, page = await _open(pw, device)
        await _to_gdpr(page)
        await page.locator("ga-setup-gdpr input[type=checkbox]").first.check()
        await page.locator("ga-setup-gdpr ha-button:not(.back)").click()
        await page.wait_for_timeout(1000)
        await browser.close()
    sent = device.posted("gdpr")
    assert len(sent) == 1
    assert int(sent[0]["x-ga-text-shown"]) >= 200, sent[0]


# ---- 4. the PIN session ends in the middle of the form -----------------------------------
async def test_a_refused_step_because_the_pin_session_ended_returns_to_the_pin_step():
    device = Device(pin_verified=True, steps_done=["pin", "gdpr"])
    device.answer["create_user"] = (403, {"error": "PIN verification required",
                                          "code": "pin_verification_required",
                                          "message": "Bitte geben Sie zuerst die PIN ein."})
    async with playwright_async.async_playwright() as pw:
        browser, page = await _open(pw, device)
        await _wait_step(page, "ga-setup-create-user")
        await _fill_submit(page)
        await _wait_step(page, "ga-setup-pin")
        assert "PIN-Bestätigung ist abgelaufen" in await page.locator("#ga-guard-pin").inner_text()
        await browser.close()


# ---- 5. storage that refuses (private mode, full or blocked storage) ----------------
QUOTA = ("Storage.prototype.setItem = function () { "
         "throw new DOMException('quota', 'QuotaExceededError'); };")
NOSTORE = ("for (const k of ['localStorage', 'sessionStorage']) "
           "Object.defineProperty(window, k, { get() { throw new DOMException('denied', 'SecurityError'); } });")


@pytest.mark.parametrize("script", [QUOTA, NOSTORE], ids=["writes-throw", "unreadable"])
async def test_a_storage_that_refuses_does_not_blank_the_wizard(script):
    """Reproduced on the unguarded page: one exception in the wizard's first
    lifecycle step (it writes the language) left no text and no buttons."""
    device = Device()
    async with playwright_async.async_playwright() as pw:
        browser = await pw.chromium.launch()
        context = await browser.new_context(viewport={"width": 390, "height": 844})
        await context.add_init_script(script)
        page = await context.new_page()
        await page.route("**/*", device.route)
        await page.goto(f"{ORIGIN}/greenautarky-setup.html")
        await page.wait_for_selector("ga-setup-welcome", timeout=8000)
        await page.wait_for_function(
            "() => document.body.innerText.length > 0 || "
            "document.querySelector('ha-panel-greenautarky-setup').shadowRoot"
            ".querySelector('ga-setup-welcome').shadowRoot.textContent.includes('Willkommen')",
            timeout=8000)
        await page.locator("ga-setup-welcome ha-button").first.click()
        await _wait_step(page, "ga-setup-pin")
        await browser.close()
