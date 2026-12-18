"""Odoo #2325 — a room member whose device is not in the registry yet is HELD
and placed when the device appears, instead of being dropped while the job
reads "succeeded".

Seam under test: the sync view (producer of the pending entry), the device
registry event (consumer that places it) and the component's Store (what
survives a Core restart). Driven through the real view and the real registries.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import pytest
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from greenautarky_site import rooms_sync
from greenautarky_site.const import DOMAIN
from greenautarky_site.rooms_sync import GARoomsSyncView

IEEE_A = "0x00158d000abcd001"
IEEE_B = "0x00158d000abcd002"


class _FakeStore:
    def __init__(self) -> None:
        self.saved: dict[str, Any] | None = None

    async def async_save(self, data: dict[str, Any]) -> None:
        self.saved = json.loads(json.dumps(data))


class _FakeRequest:
    def __init__(self, hass, body=None) -> None:
        self.app = {"hass": hass}
        self._body = body

    async def json(self):
        return self._body


def _seed(hass, state=None):
    st = state if state is not None else {"completed": False}
    hass.data[DOMAIN] = {"store": _FakeStore(), "state": st}
    return st


def _start_listeners(hass):
    # The attribute is looked up late so the test module imports on the
    # pre-change tree and FAILS in the test (a red test), not at collection.
    rooms_sync.async_setup_pending_members(hass)


def _body(resp) -> dict[str, Any]:
    return json.loads(resp.body)


async def _post(hass, rooms):
    return await GARoomsSyncView().post(_FakeRequest(hass, {"rooms": rooms}))


def _device(hass, ieee, **kw):
    return dr.async_get(hass).async_get_or_create(
        config_entry_id="test-entry",
        identifiers={("mqtt", f"zigbee2mqtt_{ieee}")},
        name=ieee,
        **kw,
    )


def _area_of(hass, ieee):
    for d in dr.async_get(hass).devices.values():
        if any(ieee in str(p) for pair in d.identifiers for p in pair):
            return d.area_id
    raise AssertionError(f"{ieee} not in the registry")


@pytest.fixture
def config_entry(hass):
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    entry = MockConfigEntry(domain="mqtt", entry_id="test-entry")
    entry.add_to_hass(hass)
    return entry


ROOM = {"name": "Wohnzimmer", "ref": "room_a", "kind": "living_room"}


# ─── the defect: placed when the device appears ─────────────────────────


async def test_unknown_member_is_placed_when_the_device_joins_later(hass, config_entry):
    _seed(hass)
    _start_listeners(hass)

    resp = await _post(hass, [{**ROOM, "members": [IEEE_A]}])
    assert _body(resp)["rooms"][0]["members_assigned"] == 0

    _device(hass, IEEE_A)  # the interview finishes, the device appears
    await hass.async_block_till_done()

    assert _area_of(hass, IEEE_A) == "room_a"


async def test_a_resident_move_after_the_late_placement_stays(hass, config_entry):
    state = _seed(hass)
    _start_listeners(hass)
    areas = ar.async_get(hass)
    residents_room = areas.async_create("Papas Zimmer")

    await _post(hass, [{**ROOM, "members": [IEEE_A]}])
    # The device joins and the resident puts it in their own room at once.
    _device(hass, IEEE_A, suggested_area=None)
    dev = [d for d in dr.async_get(hass).devices.values()][0]
    dr.async_get(hass).async_update_device(dev.id, area_id=residents_room.id)
    await hass.async_block_till_done()

    assert _area_of(hass, IEEE_A) == residents_room.id
    assert IEEE_A not in state.get(rooms_sync.PENDING_KEY, {})


async def test_a_device_with_an_area_on_arrival_is_not_moved(hass, config_entry):
    """The device is created already in an area (HA suggested_area)."""
    _seed(hass)
    _start_listeners(hass)
    await _post(hass, [{**ROOM, "members": [IEEE_A]}])

    _device(hass, IEEE_A, suggested_area="Flur")
    await hass.async_block_till_done()

    assert _area_of(hass, IEEE_A) != "room_a"
    assert _area_of(hass, IEEE_A) is not None


async def test_other_devices_are_untouched(hass, config_entry):
    _seed(hass)
    _start_listeners(hass)
    await _post(hass, [{**ROOM, "members": [IEEE_A]}])
    _device(hass, IEEE_B)
    await hass.async_block_till_done()
    assert _area_of(hass, IEEE_B) is None


async def test_room_deleted_before_the_join_means_no_placement(hass, config_entry):
    _seed(hass)
    _start_listeners(hass)
    await _post(hass, [{**ROOM, "members": [IEEE_A]}])
    ar.async_get(hass).async_delete("room_a")

    _device(hass, IEEE_A)
    await hass.async_block_till_done()
    assert _area_of(hass, IEEE_A) is None


# ─── persistence ────────────────────────────────────────────────────────


async def test_pending_is_persisted_and_survives_a_restart(hass, config_entry):
    state = _seed(hass)
    await _post(hass, [{**ROOM, "members": [IEEE_A]}])
    saved = hass.data[DOMAIN]["store"].saved
    assert IEEE_A in saved[rooms_sync.PENDING_KEY]

    # "Restart": new in-memory state loaded from what was saved, listeners new.
    _seed(hass, state=dict(saved))
    _start_listeners(hass)
    _device(hass, IEEE_A)
    await hass.async_block_till_done()
    assert _area_of(hass, IEEE_A) == "room_a"


async def test_a_device_that_joined_while_nobody_listened_is_caught_up(hass, config_entry):
    _seed(hass)
    await _post(hass, [{**ROOM, "members": [IEEE_A]}])
    _device(hass, IEEE_A)  # no listener yet
    assert _area_of(hass, IEEE_A) is None

    _start_listeners(hass)  # catch-up pass at setup
    await hass.async_block_till_done()
    assert _area_of(hass, IEEE_A) == "room_a"


async def test_a_later_sync_places_an_earlier_pending_member(hass, config_entry):
    """Same path without any listener: the next sync sweeps the waiting list."""
    _seed(hass)
    await _post(hass, [{**ROOM, "members": [IEEE_A]}])
    _device(hass, IEEE_A)
    resp = await _post(hass, [{"name": "Küche", "ref": "room_b", "kind": "kitchen"}])
    assert _body(resp)["placed"] == 1
    assert _area_of(hass, IEEE_A) == "room_a"


# ─── what the response says ─────────────────────────────────────────────


async def test_response_counts_placed_pending_dropped(hass, config_entry):
    _seed(hass)
    _device(hass, IEEE_A)

    resp = await _post(hass, [{**ROOM, "members": [IEEE_A, IEEE_B, "garbage"]}])
    body = _body(resp)

    assert (body["placed"], body["pending"], body["dropped"]) == (1, 1, 1)
    assert body["pending_total"] == 1
    room = body["rooms"][0]
    assert room["members_pending"] == [IEEE_B]
    assert room["members_dropped"] == ["garbage"]
    # Legacy field keeps meaning "not placed now".
    assert sorted(room["members_unknown"]) == sorted([IEEE_B, "garbage"])


async def test_a_member_placed_directly_leaves_the_waiting_list(hass, config_entry):
    state = _seed(hass)
    await _post(hass, [{**ROOM, "members": [IEEE_A]}])
    assert IEEE_A in state[rooms_sync.PENDING_KEY]
    _device(hass, IEEE_A)
    resp = await _post(hass, [{**ROOM, "members": [IEEE_A]}])
    assert IEEE_A not in state[rooms_sync.PENDING_KEY]
    assert _body(resp)["pending_total"] == 0


async def test_the_waiting_list_has_a_cap(hass, config_entry, monkeypatch):
    _seed(hass)
    monkeypatch.setattr(rooms_sync, "MAX_PENDING", 1, raising=False)
    resp = await _post(hass, [{**ROOM, "members": [IEEE_A, IEEE_B]}])
    body = _body(resp)
    assert (body["pending"], body["dropped"]) == (1, 1)


# ─── no silent forever-pending ──────────────────────────────────────────


async def test_pending_expires_and_says_so(hass, config_entry, caplog):
    state = _seed(hass)
    await _post(hass, [{**ROOM, "members": [IEEE_A]}])
    old = (dt_util.utcnow() - rooms_sync.PENDING_TTL - timedelta(days=1)).isoformat()
    state[rooms_sync.PENDING_KEY][IEEE_A]["since"] = old

    with caplog.at_level("WARNING"):
        resp = await _post(hass, [{**ROOM}])
    body = _body(resp)

    assert body["expired"] == 1
    assert body["pending_total"] == 0
    assert any("expired" in r.message and IEEE_A in r.message for r in caplog.records)


async def test_a_redelivery_does_not_keep_an_entry_alive(hass, config_entry):
    state = _seed(hass)
    await _post(hass, [{**ROOM, "members": [IEEE_A]}])
    first = state[rooms_sync.PENDING_KEY][IEEE_A]["since"]
    await _post(hass, [{**ROOM, "members": [IEEE_A]}])
    assert state[rooms_sync.PENDING_KEY][IEEE_A]["since"] == first


async def test_expired_entry_is_not_placed_on_a_late_join(hass, config_entry):
    state = _seed(hass)
    _start_listeners(hass)
    await _post(hass, [{**ROOM, "members": [IEEE_A]}])
    state[rooms_sync.PENDING_KEY][IEEE_A]["since"] = (
        dt_util.utcnow() - rooms_sync.PENDING_TTL - timedelta(days=1)
    ).isoformat()
    _device(hass, IEEE_A)
    await hass.async_block_till_done()
    assert _area_of(hass, IEEE_A) is None


async def test_the_waiting_list_is_readable(hass, config_entry):
    _seed(hass)
    await _post(hass, [{**ROOM, "members": [IEEE_A]}])
    resp = await rooms_sync.GARoomsPendingView().get(_FakeRequest(hass))
    body = _body(resp)
    assert body["count"] == 1
    item = body["pending"][0]
    assert item["ieee"] == IEEE_A and item["area_id"] == "room_a"
    assert item["expires_at"] > item["since"]


# ─── the name follows once the entities exist ───────────────────────────


async def test_late_placed_device_is_named_when_its_entity_appears(hass, config_entry):
    _seed(hass)
    _start_listeners(hass)
    await _post(hass, [{**ROOM, "members": [IEEE_A]}])
    dev = _device(hass, IEEE_A)  # entities do not exist yet
    await hass.async_block_till_done()
    assert dr.async_get(hass).async_get(dev.id).name_by_user is None

    er.async_get(hass).async_get_or_create(
        "climate", "mqtt", "valve_a", device_id=dev.id, config_entry=config_entry)
    await hass.async_block_till_done()

    assert dr.async_get(hass).async_get(dev.id).name_by_user == "Thermostat 1"
