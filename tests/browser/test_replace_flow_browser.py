import os

import pytest

from .test_setup_guard_browser import (  # noqa: F401
    ORIGIN,
    Device,
    _open,
    _step,
    _wait_step,
)

if os.environ.get("GA_REQUIRE_BROWSER"):
    import playwright.async_api as playwright_async
else:
    playwright_async = pytest.importorskip(
        "playwright.async_api", reason="playwright not installed"
    )

pytestmark = [pytest.mark.browser, pytest.mark.asyncio]


_FORM = ("() => { const e = document.querySelector('ha-panel-greenautarky-setup').shadowRoot"
         ".querySelector('ga-setup-create-user'); return e ? JSON.stringify(e._newUser) : ''; }")
_WANT = '{"email":"a@example.invalid","password":"Correct-horse-1","password_confirm":"Correct-horse-1"}'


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
        if (await page.evaluate(_FORM)).replace(" ", "") == _WANT:
            break
    else:
        raise AssertionError("the form never held what was typed: " + await page.evaluate(_FORM))
    await cu.locator("ha-button, button").filter(has_text="Konto erstellen").first.click()


async def test_same_address_409_offer_shows_replace_button_and_sends_flag():
    device = Device(pin_verified=True, steps_done=["pin", "gdpr", "account"])
    device.answer["create_user"] = (409, {"code": "account_exists", "hint": "a***@example.invalid",
                                          "replaceable": True, "message": "Auf diesem Gerät wurde bereits ein Konto angelegt (a***)."})
    bodies = []
    async with playwright_async.async_playwright() as pw:
        browser, page = await _open(pw, device)
        page.on("request", lambda r: bodies.append(r.post_data) if r.url.endswith("/create_user") else None)
        await _wait_step(page, "ga-setup-create-user")
        await _fill_submit(page)
        await page.wait_for_timeout(1500)
        btn = page.locator("ga-setup-create-user .replace-account, ga-setup-create-user ha-button.replace-account")
        n = await btn.count()
        assert n >= 1
        await btn.first.click()
        await page.wait_for_timeout(800)
        await browser.close()
    assert any(b and '"replace_account":true' in b.replace(" ", "") for b in bodies), bodies


async def test_the_real_wizard_never_posts_telemetry_over_http():
    """It stores the decision over the websocket: the X-GA-Text-Shown check never runs there."""
    import pathlib
    s = (pathlib.Path(__file__).resolve().parents[2] / "src/greenautarky_site/frontend_bundle/frontend_latest/greenautarky-setup.c38bf37cf2f3869e.js").read_text()
    assert "/telemetry" not in s and "greenautarky_telemetry/set" in s


async def test_429_message_shown_to_resident_is_the_servers_text():
    device = Device(pin_verified=True, steps_done=["pin", "gdpr"])
    device.answer["create_user"] = (429, {"code": "rate_limited", "message": "Zu viele Versuche. Bitte warten Sie 10 Minuten und versuchen Sie es dann erneut.", "retry_after": 600})
    async with playwright_async.async_playwright() as pw:
        browser, page = await _open(pw, device)
        await _wait_step(page, "ga-setup-create-user")
        await _fill_submit(page)
        await page.wait_for_timeout(1500)
        txt = await page.evaluate("() => { let s=''; const f=(x)=>{if(x.nodeType===3)s+=x.textContent+' ';else if(x.nodeType===1||x.nodeType===11){if(x.shadowRoot)f(x.shadowRoot);x.childNodes.forEach(f)}}; f(document.body); return s }")
        await browser.close()
    assert "Zu viele Versuche" in txt


# ---- the telemetry decision goes over the websocket, not by POST ------------------
async def _telemetry_page(page, calls):
    """The compiled wizard on its telemetry step with a recording stand-in for hass."""
    await page.expose_function("ga_ws", lambda kind: calls.append(kind))
    await page.evaluate(
        """() => { const p = document.querySelector('ha-panel-greenautarky-setup');
          p.hass = { callWS: async (m) => { await window.ga_ws(m.type); return { consent_is_stale: false }; },
                     language: 'de', locale: { language: 'de' } };
          p._goForward('analytics'); return p.updateComplete; }""")
    await _wait_step(page, "ga-setup-analytics")


async def _press_save_like_a_finger(page):
    button = page.locator("ga-setup-analytics ha-button:not(.back)").first
    await button.scroll_into_view_if_needed()
    box = await button.bounding_box()
    await page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    await page.wait_for_timeout(800)


async def test_telemetry_with_text_is_stored_over_the_websocket():
    device = Device()
    async with playwright_async.async_playwright() as pw:
        browser, page = await _open(pw, device)
        sent: list = []
        await _telemetry_page(page, sent)
        await _press_save_like_a_finger(page)
        await browser.close()
    assert "greenautarky_telemetry/set" in sent, sent


async def test_telemetry_on_a_page_without_text_cannot_be_stored_over_the_websocket():
    """The protection for the telemetry decision is the inert page, not a server check."""
    device = Device()
    async with playwright_async.async_playwright() as pw:
        browser, page = await _open(pw, device)
        sent: list = []
        await _telemetry_page(page, sent)
        await page.evaluate("() => { const p = document.querySelector('ha-panel-greenautarky-setup');"
                            " p._rebuildLocalize = async () => {}; p.localize = () => ''; return p.updateComplete; }")
        await page.wait_for_selector("#ga-guard-notext", timeout=6000)
        await _press_save_like_a_finger(page)
        await browser.close()
    assert "greenautarky_telemetry/set" not in sent, sent
    assert device.posted("complete") == []
