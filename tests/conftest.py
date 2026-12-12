"""Shared pytest fixtures for greenautarky-site tests.

Most tests need a hass instance that has our integration set up + a
clean Store so they don't bleed state. The ``custom_integrations``
fixture from ``pytest-homeassistant-custom-component`` registers our
package as a discoverable custom_component for the duration of the
test.
"""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile
from pathlib import Path

import pytest
import pytest_homeassistant_custom_component.common as _ha_common

# EACH PYTEST PROCESS GETS ITS OWN CONFIG DIR.
#
# The harness' config dir lives inside the installed package and is shared by
# every session on that venv: two runs at once (the suite and the browser tier,
# or two branches) deleted and rewrote each other's PIN and reset files. Replace
# it - before any test module imports the name - by a private copy that is
# removed at exit.
_ORIGINAL_CONFIG_DIR = _ha_common.get_test_config_dir()
_RUN_CONFIG_DIR = tempfile.mkdtemp(prefix="ga-site-test-config-")
shutil.copytree(_ORIGINAL_CONFIG_DIR, _RUN_CONFIG_DIR, dirs_exist_ok=True, symlinks=True)
atexit.register(shutil.rmtree, _RUN_CONFIG_DIR, ignore_errors=True)


def _per_run_config_dir(*add_path: str) -> str:
    return os.path.join(_RUN_CONFIG_DIR, *add_path)


_ha_common.get_test_config_dir = _per_run_config_dir
get_test_config_dir = _per_run_config_dir


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Auto-yield so every test sees our component as a known custom_component."""
    yield


@pytest.fixture(autouse=True)
def clean_shared_config_dir():
    """Remove GA-owned files from the harness' config dir around every test.

    ``pytest-homeassistant-custom-component``'s config dir lives INSIDE the
    installed package (``…/site-packages/pytest_homeassistant_custom_component/
    testing_config``), so it is shared by every test in a session and survives
    across sessions, temp dirs and branches. Anything a test writes there is
    still there for the next one.

    That bit for real: a PIN file written by the Danger-Zone tests made
    ``_pin_required`` true for a later module, whose create-user call then got
    a 403 "PIN verification required". Worse, the leftover made the failure
    look pre-existing when re-checked on a pristine tree — the file was still
    on disk from the previous run.
    """
    from greenautarky_site.const import (
        MASTER_USERS_FILE,
        PIN_FILE,
        RESET_REQUEST_FILE,
        RESET_STATUS_FILE,
    )

    root = Path(get_test_config_dir())
    owned = (PIN_FILE, MASTER_USERS_FILE, RESET_REQUEST_FILE, RESET_STATUS_FILE)

    def _clear() -> None:
        for rel in owned:
            (root / rel).unlink(missing_ok=True)

    _clear()
    yield
    _clear()


@pytest.fixture
def integration_root() -> Path:
    """Path to the installed-in-repo copy of the integration code.

    Useful for tests that read the .html / .json files directly.
    """
    return Path(__file__).resolve().parent.parent / "src" / "greenautarky_site"


@pytest.fixture
def pin_not_under_test(monkeypatch):
    """Let wizard steps pass the PIN gate in tests whose subject is NOT the PIN.

    Until 2.12.7 a missing PIN file meant "no gate", and the harness has no PIN
    file — so every wizard test ran with the gate silently open. Since 2.12.8 the
    gate fails closed; tests about the account, ethernet or telemetry steps opt in
    here explicitly instead. The PIN gate itself is tested WITHOUT this fixture
    (test_pin_gate_fails_closed.py, test_wizard_steps_are_gated_by_the_pin.py).
    """
    from greenautarky_site.onboarding import wizard as wizard_module

    monkeypatch.setattr(wizard_module, "_check_pin_verified", lambda _hass, _request=None: None)
