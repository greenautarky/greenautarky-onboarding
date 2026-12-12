"""ga-setup-guard.js leans on names inside the compiled wizard; pin them (Odoo #2287).

The guard works from outside the compiled bytes, through the panel element's
properties and methods. If a rebuilt bundle renames one, the guard would stop
guarding while everything stays green - so the names are read from the LIVE
bundle and the LIVE guard, and a missing definition FAILS (never skips).
"""
from __future__ import annotations

import re
from pathlib import Path

from greenautarky_site.onboarding.wizard import (
    MIN_CONSENT_TEXT_CHARS,
    TEXT_SHOWN_HEADER,
)

BUNDLE = Path(__file__).resolve().parents[1] / "src/greenautarky_site/frontend_bundle"
GUARD = (BUNDLE / "ga-setup-guard.js").read_text(encoding="utf-8")
HTML = (BUNDLE / "greenautarky-setup.html").read_text(encoding="utf-8")


def _entries():
    files = [p for sub in ("frontend_latest", "frontend_es5")
             for p in (BUNDLE / sub).glob("greenautarky-setup.*.js")
             if not p.name.endswith(".gz")]
    assert len(files) == 2, files  # fail closed on zero or one inspected
    return files


def test_every_name_the_guard_uses_exists_in_both_compiled_entries():
    used = sorted(set(re.findall(r"\bp\._[A-Za-z]+\b|\bel\._[A-Za-z]+\b", GUARD)))
    used = sorted({u.split(".", 1)[1] for u in used} | {"_currentStep"})
    assert {"_goForward", "_loading", "_joinMode", "_rebuildLocalize", "_currentStep"} <= set(used), used
    for f in _entries():
        src = f.read_text(encoding="utf-8")
        for name in used:
            assert name in src, f"{f.name} has no {name}: the guard would silently stop working"
        for tag in ("ha-panel-greenautarky-setup", "ga-setup-gdpr", "ga-setup-analytics",
                    "ga-setup-create-user", "ga-setup-pin", "ga-setup-welcome"):
            assert tag in src, f"{f.name} has no {tag}"


def test_the_guard_agrees_with_the_server_on_the_text_threshold_and_the_header():
    m = re.search(r"const MIN_TEXT = (\d+);", GUARD)
    assert m, "MIN_TEXT not found in the guard"
    assert int(m.group(1)) == MIN_CONSENT_TEXT_CHARS
    assert TEXT_SHOWN_HEADER in GUARD


def test_the_setup_page_loads_the_guard_before_the_compiled_wizard():
    g = HTML.find("/greenautarky_site_static/ga-setup-guard.js")
    w = HTML.find('import("/greenautarky_site_static/frontend_latest/greenautarky-setup.')  # the executing import, not the preload
    assert 0 < g < w, (g, w)


def test_the_guard_is_served_where_the_page_asks_for_it():
    from greenautarky_site import _scan_frontend_bundle

    configs = _scan_frontend_bundle()
    assert configs, "no static paths: nothing inspected"
    served = {c.url_path: c.path for c in configs}
    url = "/greenautarky_site_static/ga-setup-guard.js"
    assert url in HTML and url in served, sorted(served)[:5]
    assert Path(served[url]).read_bytes() == (BUNDLE / "ga-setup-guard.js").read_bytes()
