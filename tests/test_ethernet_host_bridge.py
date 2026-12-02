"""The Core -> host bridge for the Ethernet choice, over its real files.

Core cannot run host commands, so it files ``ga/ga-ethernet-request.json`` and
reads ``ga/ga-ethernet-result.json``. This drives that protocol with a fake host
that behaves like ``ga-ethernet-request`` (takes the request away, answers under
the same id). What it proves is on the Core side: the request has the shape the
host accepts, an answer to ANOTHER request is never taken for ours, and when the
host never answers the request does not stay behind to fire later.

The host half (the same request shape, hostile input, the guard itself) is
tests/ga_tests/ethernet_withdraw in the OS repo.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest

from greenautarky_site.const import ETHERNET_REQUEST_FILE, ETHERNET_RESULT_FILE
from greenautarky_site.ethernet_host import HostUnavailable, async_host_request

# What the host accepts (ga-ethernet-request): pinned from its source, not derived.
HOST_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
HOST_VERBS = {"enable", "withdraw", "check"}


def _paths(hass):
    return Path(hass.config.path(ETHERNET_REQUEST_FILE)), Path(hass.config.path(ETHERNET_RESULT_FILE))


async def _fake_host(req: Path, res: Path, answer, *, answer_id=None, seen=None):
    for _ in range(600):
        if req.exists():
            doc = json.loads(req.read_text())
            req.unlink()  # what the host does first
            if seen is not None:
                seen.append(doc)
            res.write_text(json.dumps({"id": answer_id or doc["id"], "action": doc["action"], "result": answer}))
            return
        await asyncio.sleep(0.01)


@pytest.mark.parametrize("action", ["enable", "withdraw", "check"])
async def test_the_request_has_the_shape_the_host_accepts_and_the_answer_comes_back(hass, action):
    req, res = _paths(hass)
    seen: list[dict] = []
    host = asyncio.create_task(_fake_host(req, res, {"ok": True, "reason": "ok"}, seen=seen))
    got = await async_host_request(hass, action, timeout_s=5)
    await host
    assert got == {"ok": True, "reason": "ok"}
    assert len(seen) == 1 and set(seen[0]) == {"id", "action"}
    assert HOST_ID.match(seen[0]["id"]) and seen[0]["action"] in HOST_VERBS


async def test_an_answer_to_another_request_is_not_ours(hass):
    req, res = _paths(hass)
    host = asyncio.create_task(
        _fake_host(req, res, {"ok": True}, answer_id="someoneelse1")
    )
    with pytest.raises(HostUnavailable):
        await async_host_request(hass, "withdraw", timeout_s=1.2)
    await host


async def test_a_stale_answer_from_an_earlier_request_is_not_taken(hass):
    _req, res = _paths(hass)
    res.parent.mkdir(parents=True, exist_ok=True)
    res.write_text(json.dumps({"id": "oldoldold1", "result": {"ok": True}}))
    with pytest.raises(HostUnavailable):
        await async_host_request(hass, "withdraw", timeout_s=1.2)


async def test_no_answer_leaves_no_request_behind(hass):
    req, _res = _paths(hass)
    with pytest.raises(HostUnavailable):
        await async_host_request(hass, "withdraw", timeout_s=1.0)
    assert not req.exists(), "a request nobody took must not fire later"


async def test_only_the_three_verbs_can_be_filed(hass):
    for bad in ("disable", "", "withdraw; reboot"):
        with pytest.raises(ValueError):
            await async_host_request(hass, bad, timeout_s=1)
