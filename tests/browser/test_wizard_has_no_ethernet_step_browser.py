"""The setup wizard has no Ethernet step (Odoo #2262, BOSv1.6.2-rc3 gate F6).

Owner decision 2026-12-04/08: Ethernet is OFF after provisioning and only the
fleet-manager switches it on, per device. The wizard no longer asks. On rc2 the
page was shown with the toggle ON by default and its POST answered HTTP 500
(``ga-manage-ethernet`` does not exist in the Core container).

Subject: the COMMITTED bundle (the bytes devices run), served from disk, every
API answer faked. The wizard is put on its last remaining step (telemetry /
"analytics") and driven by a click; the real ``_handleStep`` runs.

Red on the pre-2262 bundle: after "analytics" the wizard shows
``ga-setup-ethernet`` and ``/complete`` is never called.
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


def _json(status: int, body: dict) -> dict:
    return {"status": status, "body": json.dumps(body),
            "content_type": "application/json"}


async def _finish_from_last_step():
    seen: list[str] = []
    async with playwright_async.async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page()

        async def route(r):
            path = r.request.url.replace(ORIGIN, "").split("?")[0]
            if path.startswith("/api/greenautarky_site/"):
                name = path.rsplit("/", 1)[-1]
                seen.append(name)
                if name == "status":
                    await r.fulfill(**_json(200, {
                        "completed": False, "gdpr_accepted": False,
                        "steps_done": [], "pin_required": False}))
                elif name == "ethernet":
                    # What rc2 devices answered.
                    await r.fulfill(**_json(500, {"message": "Failed to enable Ethernet"}))
                else:
                    await r.fulfill(**_json(200, {"status": "ok", "redirect": "/"}))
            elif path == "/greenautarky-setup.html":
                await r.fulfill(body=(BUNDLE / "greenautarky-setup.html").read_text(),
                                content_type="text/html")
            elif path.startswith(STATIC):
                f = BUNDLE / path[len(STATIC):]
                if f.is_file():
                    await r.fulfill(body=f.read_bytes(),
                                    content_type="application/javascript")
                else:
                    await r.fulfill(status=404, body="")
            elif path == "/":
                seen.append("HOME")
                await r.fulfill(body=HOME, content_type="text/html")
            else:
                await r.fulfill(status=404, body="")

        await page.route("**/*", route)
        await page.goto(f"{ORIGIN}/greenautarky-setup.html")
        await page.wait_for_selector("ha-panel-greenautarky-setup", state="attached")
        await page.wait_for_function(
            "() => customElements.get('ha-panel-greenautarky-setup') && "
            "document.querySelector('ha-panel-greenautarky-setup').localize")
        await page.evaluate(
            "() => { const p = document.querySelector('ha-panel-greenautarky-setup');"
            " p._currentStep = 'analytics'; return p.updateComplete; }")
        await page.wait_for_selector("ga-setup-analytics", state="attached")
        await page.locator("ga-setup-analytics ha-button:not(.back)").click()
        await page.wait_for_timeout(1500)
        out = {
            "path": page.url.replace(ORIGIN, ""),
            "seen": list(seen),
            "ethernet_page": await page.locator("ga-setup-ethernet").count(),
            "text": (await page.evaluate("() => document.body.innerText")
                     if "/greenautarky" in page.url else ""),
        }
        await browser.close()
        return out


async def test_the_last_step_finishes_the_setup_without_an_ethernet_page():
    out = await _finish_from_last_step()
    assert out["ethernet_page"] == 0, f"an Ethernet page is shown: {out}"
    assert "ethernet" not in out["seen"], f"the wizard talked to /ethernet: {out}"
    assert out["seen"].count("complete") == 1, f"complete not called once: {out}"
    assert out["path"] == "/", f"did not leave for the start page: {out}"


async def test_no_ethernet_string_is_reachable_from_the_wizard_step_list():
    """The progress bar counts steps from this list (ga-setup-panel); a leftover
    'ethernet' entry would leave the bar short of 100 % on the last page."""
    import re

    es = (BUNDLE / "frontend_latest").glob("greenautarky-setup.*.js")
    es5 = (BUNDLE / "frontend_es5").glob("greenautarky-setup.*.js")
    files = [p for p in (*es, *es5) if not p.name.endswith(".gz")]
    assert len(files) == 2, files  # fail closed on zero/one inspected
    for f in files:
        src = f.read_text()
        m = re.search(r'\["welcome","pin","gdpr","user","analytics"[^\]]*\]', src)
        assert m, f"step list not found in {f.name}"
        assert "ethernet" not in m.group(0), f"{f.name}: {m.group(0)}"
        assert '_goForward("ethernet")' not in src, f.name
