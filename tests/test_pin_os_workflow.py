"""The bake-pin PR is opened with the release App, never a personal token, never against master.

Reads the LIVE workflow and runs the LIVE scripts/ci/pin_os.sh with stubbed git/gh.
"""
from __future__ import annotations

import os
import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[1]
WF = (ROOT / ".github/workflows/pin-os.yml").read_text()
SCRIPT = ROOT / "scripts/ci/pin_os.sh"


def test_no_personal_access_token_in_the_workflow():
    assert "DOWNSTREAM_SYNC_PAT" not in WF
    assert not re.search(r"secrets\.[A-Z_]*PAT\b", WF)


def test_the_token_is_minted_from_the_release_app_for_the_os_repo_only():
    assert "actions/create-github-app-token@" in WF
    assert "secrets.GA_RELEASE_APP_ID" in WF and "secrets.GA_RELEASE_APP_PRIVATE_KEY" in WF
    assert re.search(r"repositories:\s*ha-operating-system\s*$", WF, re.M)
    assert re.search(r"GH_TOKEN:\s*\$\{\{\s*steps\.app-token\.outputs\.token\s*\}\}", WF)


def test_the_target_branch_is_never_master():
    m = re.search(r"OS_PIN_BASE:\s*(.+)$", WF, re.M)
    assert m, "the workflow does not pass OS_PIN_BASE"
    assert "master" not in m.group(1)


def _run(tmp_path, base):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    log = tmp_path / "calls"
    for tool in ("git", "gh"):
        (bin_ / tool).write_text(f'#!/bin/sh\necho "{tool} $*" >> "{log}"\nexit 1\n')
        (bin_ / tool).chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "GH_TOKEN": "x"}
    if base is not None:
        env["OS_PIN_BASE"] = base
    else:
        env.pop("OS_PIN_BASE", None)
    r = subprocess.run(["bash", str(SCRIPT), "9.9.9"], env=env, capture_output=True, text=True,
                       cwd=ROOT, timeout=60)
    return r, (log.read_text() if log.exists() else "")


def test_master_or_no_base_opens_nothing(tmp_path):
    for base in (None, "", "master"):
        r, calls = _run(_sub(tmp_path, base), base)
        assert r.returncode == 0, r.stderr
        assert "no pin PR opened" in r.stdout + r.stderr
        assert calls == "", f"git/gh was called for base {base!r}: {calls}"


def test_a_release_branch_is_cloned_and_used(tmp_path):
    _r, calls = _run(tmp_path, "feat/1.6-haos18")
    assert "--branch feat/1.6-haos18" in calls, calls  # stub git fails right after, by design


def _sub(tmp_path, base):
    d = tmp_path / ("none" if base is None else (base or "empty"))
    d.mkdir()
    return d
