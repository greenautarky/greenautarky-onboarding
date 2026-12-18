r"""E2E (Playwright) — a sensor that joins AFTER the rooms were delivered ends up
in its room, and the resident sees it there. Odoo #2325, rule 69.

The story: the installer places a sensor in a room in the app before the sensor
has finished its interview (or the gateway was replaced and the Zigbee restore
is still running). The rooms arrive on the device first. Before 2.18.3 that
member was dropped, the job read "succeeded", and the room stayed empty for
good. Now it is held, and when the device appears it lands in the room.

Starts where the resident starts (the Einstellungen page, as a non-admin
household master), never reads the registry for its verdict:

1. Installer path (admin token, as ga_manager does through Supervisor): rooms/sync
   with a room "Schlafzimmer" whose member is an IEEE that is not on the device.
2. The resident opens Einstellungen: the sensor is NOT listed (it is not there).
3. The sensor joins (seed service ``ga_e2e_seed.join``, the entity platform
   creates the device like zigbee2mqtt does).
4. The resident reloads Einstellungen: the sensor is listed, room "Schlafzimmer".

Also asserts the audit trail through the API: the pending list is readable
before and empty after.

Runs against the throwaway Core of ``tests/e2e/local_core/launcher.py`` (no
device needed). A canary would also do, if it has the ``ga_e2e_seed`` platform;
otherwise the join step cannot be driven and the test skips.

    GA_DEVICE_URL=... GA_DEVICE_MASTER_USERNAME=... GA_DEVICE_MASTER_PASSWORD=... \
    GA_DEVICE_ADMIN_USERNAME=... GA_DEVICE_ADMIN_PASSWORD=... [GA_E2E_SHOTS=/dir] \
    pytest tests/e2e -m e2e -k late_join
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path

import pytest

playwright_async = pytest.importorskip(
    "playwright.async_api", reason="playwright not installed"
)

pytestmark = [pytest.mark.e2e, pytest.mark.asyncio]

from device_target import DEVICE_URL  # noqa: E402
from .test_resident_settings_e2e import (  # noqa: E402
    ADMIN,
    MASTER,
    SHOTS,
    _login,
    _rows,
    _settings,
)

requires_users = pytest.mark.skipif(
    not (DEVICE_URL and all(MASTER) and all(ADMIN)),
    reason="GA_DEVICE_URL / master + admin credentials not set",
)

ROOM_NAME = "Schlafzimmer"


async def _call(pw, token: str, method: str, path: str, body=None):
    api = await pw.request.new_context(
        base_url=DEVICE_URL, extra_http_headers={"Authorization": f"Bearer {token}"})
    try:
        r = await getattr(api, method)(path, data=body) if body is not None \
            else await getattr(api, method)(path)
        return r.status, await r.json()
    finally:
        await api.dispose()


async def _shot(page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        await page.screenshot(path=str(Path(SHOTS) / f"{name}.png"), full_page=True)


@requires_users
async def test_a_sensor_that_joins_after_the_rooms_lands_in_its_room(socket_enabled) -> None:
    ieee = "0x00124b00" + secrets.token_hex(4)
    name = f"Thermostat Spaet {ieee[-4:]}"
    async with playwright_async.async_playwright() as pw:
        admin = await _login(pw, *ADMIN)
        resident = await _login(pw, *MASTER)

        # 1. rooms arrive first; the member is not on the device yet
        status, body = await _call(pw, admin, "post", "/api/greenautarky_site/rooms/sync", {
            "rooms": [{"name": ROOM_NAME, "ref": "e2e_late_room", "kind": "bedroom",
                       "members": [ieee]}]})
        assert status == 200, body
        sync_counts = (body.get("placed"), body.get("pending"), body.get("dropped"))

        # 2. the resident does not see a device that is not there
        browser, page = await _settings(pw, resident)
        try:
            assert name not in [r[0] for r in await _rows(page)]
            await _shot(page, "late-join-1-before")
        finally:
            await browser.close()

        # 3. the sensor finishes its interview
        status, _ = await _call(pw, admin, "post", "/api/services/ga_e2e_seed/join",
                                {"ieee": ieee, "name": name})
        if status == 404:
            pytest.skip("this Core has no ga_e2e_seed platform, cannot drive the late join")
        assert status == 200

        # 4. the resident sees it, in the room, without anyone placing it by hand
        browser, page = await _settings(pw, resident)
        try:
            rows = {r[0]: r for r in await _rows(page)}
            assert name in rows, sorted(rows)
            assert rows[name][1] == ROOM_NAME, rows[name]
            await _shot(page, "late-join-2-after")
        finally:
            await browser.close()

        # The resident-visible outcome is asserted first (above); these are the
        # audit trail: the sync said "partial" in numbers, and the list is empty.
        assert sync_counts == (0, 1, 0), sync_counts
        status, listed = await _call(pw, admin, "get", "/api/greenautarky_site/rooms/pending")
        assert status == 200 and ieee not in [p["ieee"] for p in listed["pending"]], listed
