"""Settings shows the SAME privacy notice, at the SAME version, as the wizard.

The wizard's Ethernet step is compiled into the committed bundle
(``ui.panel.greenautarky_setup.ethernet.*``). Settings serves
``ethernet_settings.ETHERNET_NOTICE``. Two copies of one legal text drift, so:

* the served text is compared with the strings IN THE BUNDLE, word for word;
* the text is pinned by hash to its version: editing a word without bumping
  ``ETHERNET_NOTICE_VERSION`` fails here, because a changed notice is a new
  version and must ask again.

If the extraction stops finding the strings, this FAILS (never skips).
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from greenautarky_site.const import CONSENT_TYPES, ETHERNET_NOTICE_VERSION
from greenautarky_site.ethernet_settings import ETHERNET_NOTICE

BUNDLE = Path(__file__).resolve().parent.parent / "src" / "greenautarky_site" / "frontend_bundle"
KEYS = ("header", "intro", "warning", "toggle_heading", "toggle_description")

# version -> sha256 of the canonical JSON of ETHERNET_NOTICE. Pinned constants.
PINNED = {1: "87cad3b17c697d234deb09812fc8fc4a628e8bcf6354c481767501ff59f1d8b9"}


def _bundle_strings(flavour: str) -> dict[str, dict[str, str]]:
    """{'de': {key: text}, 'en': {...}} from the compiled wizard bundle."""
    files = sorted((BUNDLE / flavour).glob("*.js"))
    out: dict[str, dict[str, str]] = {"de": {}, "en": {}}
    pat = re.compile(r'"ui\.panel\.greenautarky_setup\.ethernet\.(\w+)":"((?:[^"\\]|\\.)*)"')
    for f in files:
        txt = f.read_text(encoding="utf-8", errors="replace")
        # each language table is one object literal; the ethernet keys of one
        # table sit together, so split on the header key that starts each.
        matches = list(pat.finditer(txt))
        langs: list[dict[str, str]] = []
        cur: dict[str, str] = {}
        for m in matches:
            k, v = m.group(1), json.loads('"' + m.group(2) + '"')
            if k in cur:
                langs.append(cur)
                cur = {}
            cur[k] = v
        if cur:
            langs.append(cur)
        for tbl in langs:
            if tbl.get("header") == "Netzwerk-Einstellungen":
                out["de"] = tbl
            elif tbl.get("header") == "Network settings":
                out["en"] = tbl
    return out


@pytest.mark.parametrize("flavour", ["frontend_latest", "frontend_es5"])
def test_settings_serves_the_wizards_words(flavour):
    found = _bundle_strings(flavour)
    for lang in ("de", "en"):
        assert set(KEYS) <= set(found[lang]), (
            f"{flavour}/{lang}: the extraction did not find the wizard's Ethernet "
            f"strings (found {sorted(found[lang])}) - fix the extraction, never skip"
        )
        for k in KEYS:
            assert ETHERNET_NOTICE[lang][k] == found[lang][k], (
                f"{flavour} {lang}.{k}: Settings says {ETHERNET_NOTICE[lang][k]!r}, "
                f"the wizard says {found[lang][k]!r}"
            )


def test_the_text_cannot_change_without_a_new_version():
    digest = hashlib.sha256(
        json.dumps(ETHERNET_NOTICE, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    assert "ethernet" not in CONSENT_TYPES  # #100: not a consent type, no repair issue
    version = ETHERNET_NOTICE_VERSION
    assert version in PINNED, f"consent version {version} has no pinned text hash"
    assert PINNED[version] == digest, (
        f"the Ethernet notice changed (sha256 {digest}) but is still version {version}. "
        "A changed notice is a new consent version: bump const.ETHERNET_NOTICE_VERSION "
        "and pin the new hash."
    )
