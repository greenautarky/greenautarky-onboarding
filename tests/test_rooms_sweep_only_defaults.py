"""The first-sync sweep deletes only what is provably not the resident's (Odoo #1040).

It exists for ONE job: Home Assistant's own onboarding seeds Living Room /
Kitchen / Bedroom (with icons), and ref-only matching never adopts them. It used
to delete EVERY empty area the payload did not claim, so a room a resident
created before the first GA sync was deleted with them.
"""
from __future__ import annotations

from datetime import timedelta

from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util
from test_rooms_sync import (  # noqa: F401  (fixtures by name)
    _add_zigbee_device,
    _body,
    _post,
    _resident_began_the_wizard,
    _seed,
    config_entry,
)

ONE_ROOM = {"rooms": [{"ref": "room_new", "name": "Bad", "members": ["0x00158d000abcd003"]}]}


def _ha_onboarding_defaults(hass, names=("Living Room", "Kitchen", "Bedroom")):
    """What HA's onboarding creates: default names, its icons, one loop."""
    icons = {"Living Room": "mdi:sofa", "Kitchen": "mdi:stove", "Bedroom": "mdi:bed",
             "Wohnzimmer": "mdi:sofa", "Küche": "mdi:stove", "Schlafzimmer": "mdi:bed"}
    reg = ar.async_get(hass)
    return [reg.async_create(n, icon=icons[n]) for n in names]


def _names(hass):
    return {a.name for a in ar.async_get(hass).async_list_areas()}


async def test_a_residents_empty_room_survives_the_first_sync(hass):
    """The reviewer's case."""
    st = _seed(hass)
    ar.async_get(hass).async_create("Hobbyraum")
    _resident_began_the_wizard(st, minutes_from_now=-1)   # made AFTER the wizard began
    resp = await _post(hass, ONE_ROOM)
    assert "Hobbyraum" in _names(hass), f"swept={resp.body}"


async def test_untouched_ha_defaults_are_still_swept_next_to_the_residents_room(hass):
    """The purpose it was written for is still served."""
    st = _seed(hass)
    _ha_onboarding_defaults(hass)
    ar.async_get(hass).async_create("Hobbyraum")
    _resident_began_the_wizard(st)
    resp = await _post(hass, ONE_ROOM)
    assert _body(resp)["swept"] == 3
    assert _names(hass) == {"Bad", "Hobbyraum"}


async def test_german_onboarding_defaults_are_swept_too(hass):
    st = _seed(hass)
    _ha_onboarding_defaults(hass, ("Wohnzimmer", "Küche", "Schlafzimmer"))
    _resident_began_the_wizard(st)
    resp = await _post(hass, ONE_ROOM)
    assert _body(resp)["swept"] == 3 and _names(hass) == {"Bad"}


async def test_a_renamed_default_stays(hass):
    st = _seed(hass)
    living, _kitchen, _bedroom = _ha_onboarding_defaults(hass)
    _resident_began_the_wizard(st)
    ar.async_get(hass).async_update(living.id, name="Hobbyecke")
    resp = await _post(hass, ONE_ROOM)
    assert "Hobbyecke" in _names(hass) and _body(resp)["swept"] == 2


async def test_an_edited_default_stays(hass):
    """Same name, but somebody touched it (a label, an alias, a floor)."""
    st = _seed(hass)
    _living, kitchen, _bedroom = _ha_onboarding_defaults(hass)
    _resident_began_the_wizard(st)
    ar.async_get(hass).async_update(kitchen.id, aliases={"Kochnische"})
    await _post(hass, ONE_ROOM)
    assert "Kitchen" in _names(hass)


async def test_a_default_with_a_device_stays(hass, config_entry):  # noqa: F811
    st = _seed(hass)
    _living, kitchen, _bedroom = _ha_onboarding_defaults(hass)
    _resident_began_the_wizard(st)
    dev = _add_zigbee_device(hass, "00158d000abcd001")
    dr.async_get(hass).async_update_device(dev.id, area_id=kitchen.id)
    resp = await _post(hass, ONE_ROOM)
    assert "Kitchen" in _names(hass) and _body(resp)["swept"] == 2


async def test_a_default_named_room_the_resident_made_later_stays(hass):
    """Same name, id and no edits as a default - but created at another time, so no sibling."""
    st = _seed(hass)
    _resident_began_the_wizard(st)
    mine = ar.async_get(hass).async_create("Kitchen")  # no icon: typed in by hand
    ar.async_get(hass).async_create("Bedroom")
    # make the two far apart in time: they are not one onboarding loop
    reg = ar.async_get(hass)
    later = mine.created_at + timedelta(days=3)
    reg.areas.data[mine.id] = reg.areas.data[mine.id].__class__(
        **{**{f: getattr(mine, f) for f in ("aliases", "floor_id", "humidity_entity_id", "icon", "id",
                                            "labels", "name", "picture", "temperature_entity_id")},
           "created_at": later, "modified_at": later})
    await _post(hass, ONE_ROOM)
    assert "Kitchen" in _names(hass), "a lone default-named room was swept"
    assert dt_util.utcnow() is not None


async def test_a_lone_default_named_area_stays(hass):
    st = _seed(hass)
    ar.async_get(hass).async_create("Kitchen", icon="mdi:stove")
    _resident_began_the_wizard(st)
    await _post(hass, ONE_ROOM)
    assert "Kitchen" in _names(hass)


async def test_nothing_is_swept_when_ha_gives_no_default_names(hass, monkeypatch):
    from greenautarky_site import rooms_sync

    async def none(_hass):
        return {}

    monkeypatch.setattr(rooms_sync, "_default_area_names", none)
    st = _seed(hass)
    _ha_onboarding_defaults(hass)
    _resident_began_the_wizard(st)
    resp = await _post(hass, ONE_ROOM)
    assert _body(resp)["swept"] == 0 and {"Living Room", "Kitchen", "Bedroom"} <= _names(hass)


async def test_a_ga_area_dropped_from_the_payload_behaves_as_before(hass):
    """A later sync never sweeps: a ref that disappears from the payload leaves its area."""
    _seed(hass)
    await _post(hass, {"rooms": [{"ref": "room_a", "name": "A"}, {"ref": "room_b", "name": "B"}]})
    resp = await _post(hass, {"rooms": [{"ref": "room_a", "name": "A"}]})
    assert _body(resp)["swept"] == 0
    assert {"A", "B"} <= _names(hass)
