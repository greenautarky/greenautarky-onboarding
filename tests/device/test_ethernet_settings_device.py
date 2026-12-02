"""DEVICE tests — the resident's Ethernet choice in Settings, on a REAL device.

Over the shipped system (component + Core + the host bridge as baked), proves:

* the route is master/admin only;
* GET answers from the DEVICE: the notice at the wizard's version, and whether
  the switch may be thrown right now, with the host's own reason;
* when the device says it may NOT be withdrawn (no LTE declared, or no working
  alternative uplink), POST ``enable_ethernet=false`` is REFUSED with 409 and the
  consent record is unchanged. That is the server-side half of the rule and it
  is non-destructive, so it runs on any canary.

The destructive half (a withdrawal that is ALLOWED, taking Ethernet down) is
deliberately not here: it can cut the session. It is in the OS suite
tests/ga_tests/ethernet_withdraw_device (guarded by carrier) and was driven by
hand on a bench device with another uplink.

    GA_DEVICE_URL=http://<device-ip>[:<port>] \
    GA_DEVICE_MASTER_USERNAME=... GA_DEVICE_MASTER_PASSWORD=... \
    pytest tests/device/test_ethernet_settings_device.py -m device

CANARIES ONLY.
"""

from __future__ import annotations

import os

import aiohttp
import pytest

pytestmark = [pytest.mark.device, pytest.mark.asyncio]

from device_target import CLIENT_ID, DEVICE_URL  # noqa: E402

MASTER_USERNAME = os.environ.get("GA_DEVICE_MASTER_USERNAME", "")
MASTER_PASSWORD = os.environ.get("GA_DEVICE_MASTER_PASSWORD", "")
API = f"{DEVICE_URL}/api/greenautarky_site"

requires_device = pytest.mark.skipif(
    not (DEVICE_URL and MASTER_USERNAME and MASTER_PASSWORD),
    reason="GA_DEVICE_URL / GA_DEVICE_MASTER_USERNAME / GA_DEVICE_MASTER_PASSWORD not set",
)


async def _login(session) -> str:
    async with session.post(
        f"{DEVICE_URL}/auth/login_flow",
        json={"client_id": CLIENT_ID, "handler": ["homeassistant", None], "redirect_uri": CLIENT_ID},
    ) as resp:
        flow = await resp.json()
    async with session.post(
        f"{DEVICE_URL}/auth/login_flow/{flow['flow_id']}",
        json={"client_id": CLIENT_ID, "username": MASTER_USERNAME, "password": MASTER_PASSWORD},
    ) as resp:
        code = (await resp.json())["result"]
    async with session.post(
        f"{DEVICE_URL}/auth/token",
        data={"grant_type": "authorization_code", "code": code, "client_id": CLIENT_ID},
    ) as resp:
        return (await resp.json())["access_token"]


@requires_device
async def test_get_answers_from_the_device_and_a_forbidden_withdrawal_is_refused():
    async with aiohttp.ClientSession() as session:
        async with session.get(f"{API}/ethernet_settings") as r:
            assert r.status == 401, "the route must not be open"
        headers = {"Authorization": f"Bearer {await _login(session)}"}
        async with session.get(f"{API}/ethernet_settings", headers=headers) as r:
            assert r.status == 200
            got = await r.json()
        assert got["notice"]["version"] == 1
        assert got["host"] == "ok", f"the device did not answer the check: {got}"
        if got["can_disable"]:
            pytest.skip("this device may withdraw right now; the refusal path needs one that may not")
        assert got["reason"], "a locked switch must say why"
        if not got["enabled"]:
            pytest.skip("Ethernet is off on this device; nothing to withdraw")
        before = got["consent"]
        async with session.post(
            f"{API}/ethernet_settings", headers=headers, json={"enable_ethernet": False}
        ) as r:
            assert r.status == 409, await r.text()
            assert (await r.json())["reason"] == got["reason"]
        async with session.get(f"{API}/ethernet_settings", headers=headers) as r:
            assert (await r.json())["consent"] == before, "a refused withdrawal changed the record"
