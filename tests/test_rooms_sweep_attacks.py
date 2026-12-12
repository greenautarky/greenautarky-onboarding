"""Attacks on the first-sync sweep, from the independent review of #105/#106.

The sweep is housekeeping and must never cost a sync; it deletes only what is
provably not the resident's: HA's untouched onboarding defaults that were made
BEFORE the resident began the wizard (the time anchor).
"""
from __future__ import annotations

from homeassistant.helpers import area_registry as ar
from test_rooms_sweep_only_defaults import ONE_ROOM, _ha_onboarding_defaults, _names
from test_rooms_sync import _body, _post, _resident_began_the_wizard, _seed

from greenautarky_site import rooms_sync


def _mk(hass, names, icon=None):
    reg = ar.async_get(hass)
    return [reg.async_create(n, icon=icon) for n in names]


# ---- the time anchor -------------------------------------------------------------
async def test_a_fresh_device_sweeps_the_ha_defaults_on_the_first_sync_before_the_wizard(hass):
    """The normal path: the installer's rooms arrive BEFORE the resident's wizard.

    No consent, wizard not completed: no resident exists, so no room can be
    theirs and the untouched defaults go, as the sweep always did.
    """
    _seed(hass)                          # {"completed": False}, no consent
    _ha_onboarding_defaults(hass)
    resp = await _post(hass, ONE_ROOM)
    assert _body(resp)["swept"] == 3 and _names(hass) == {"Bad"}


async def test_a_fresh_device_still_keeps_everything_that_is_not_an_untouched_default(hass):
    _seed(hass)
    reg = ar.async_get(hass)
    reg.async_create("Hobbyraum")                       # not a default name
    reg.async_create("Küche", icon="mdi:home")          # default name, foreign icon
    reg.async_create("Wohnzimmer")                      # default name but no sibling here
    await _post(hass, ONE_ROOM)
    assert {"Hobbyraum", "Küche", "Wohnzimmer"} <= _names(hass)


async def test_unknown_wizard_state_sweeps_nothing(hass):
    """Completed with no consent on record, or consents we cannot read: inconsistent."""
    for bad in ({"completed": True}, {"completed": False, "consents": "garbage"},
                {"completed": False, "consents": {"gdpr": {"version": 1}}},
                {"completed": False, "consents": {"gdpr": {"accepted_at": "not-a-date"}}}):
        for area in list(ar.async_get(hass).async_list_areas()):
            ar.async_get(hass).async_delete(area.id)
        st = _seed(hass)
        st.update(bad)
        rooms_sync_state = st.pop(rooms_sync.STATE_KEY, None)  # first sync every time
        assert rooms_sync_state is None
        _ha_onboarding_defaults(hass)
        resp = await _post(hass, ONE_ROOM)
        assert _body(resp)["swept"] == 0, bad
        assert {"Living Room", "Kitchen", "Bedroom"} <= _names(hass), bad


def test_an_unreadable_store_is_an_unknown_state():
    for bad in (None, [], "x", 3):
        assert rooms_sync._wizard_started_at(bad) is None


async def test_default_named_rooms_made_after_the_wizard_began_stay(hass):
    """The commonest German names, in one loop (an import, a restore, a batch tool), no icon."""
    st = _seed(hass)
    _mk(hass, ["Wohnzimmer", "Küche", "Schlafzimmer"])
    _resident_began_the_wizard(st, minutes_from_now=-1)
    await _post(hass, ONE_ROOM)
    assert {"Wohnzimmer", "Küche", "Schlafzimmer"} <= _names(hass)


async def test_even_with_the_default_icons_a_room_made_after_the_wizard_began_stays(hass):
    st = _seed(hass)
    _ha_onboarding_defaults(hass, ("Wohnzimmer", "Küche", "Schlafzimmer"))
    _resident_began_the_wizard(st, minutes_from_now=-1)
    await _post(hass, ONE_ROOM)
    assert {"Wohnzimmer", "Küche", "Schlafzimmer"} <= _names(hass)


async def test_gas_own_german_seed_is_swept_as_before(hass):
    """GA seeds German defaults at the boot of a fresh or wiped site, before any wizard."""
    from greenautarky_site.site_defaults import async_seed_default_areas

    st = _seed(hass)
    made = await async_seed_default_areas(hass, {"completed": False, "steps_done": []})
    assert len(made) == 3
    _resident_began_the_wizard(st)
    resp = await _post(hass, ONE_ROOM)
    assert _body(resp)["swept"] == 3 and _names(hass) == {"Bad"}


# ---- the fingerprints: the id check and the icon check ------------------------------
async def test_a_room_renamed_into_a_default_name_keeps_its_old_id_and_stays(hass):
    """The id check: the name and the siblings match, only the id tells it was renamed."""
    st = _seed(hass)
    reg = ar.async_get(hass)
    a = reg.async_create("Hobbyraum")
    b = reg.async_create("Werkstatt")
    reg.async_update(a.id, name="Küche")
    reg.async_update(b.id, name="Wohnzimmer")
    _resident_began_the_wizard(st)
    await _post(hass, ONE_ROOM)
    assert {"Küche", "Wohnzimmer"} <= _names(hass)


async def test_a_default_name_with_an_icon_the_resident_chose_stays(hass):
    """The icon check."""
    st = _seed(hass)
    _mk(hass, ["Wohnzimmer", "Küche", "Schlafzimmer"], icon="mdi:home")
    _resident_began_the_wizard(st)
    await _post(hass, ONE_ROOM)
    assert {"Wohnzimmer", "Küche", "Schlafzimmer"} <= _names(hass)


async def test_the_default_icon_or_none_is_recognised(hass):
    st = _seed(hass)
    reg = ar.async_get(hass)
    reg.async_create("Küche")                       # none
    reg.async_create("Wohnzimmer", icon="mdi:sofa")  # the default one
    _resident_began_the_wizard(st)
    resp = await _post(hass, ONE_ROOM)
    assert _body(resp)["swept"] == 2


# ---- a failing sweep never costs the sync ----------------------------------------------
def _saved_ref_map(hass):
    return hass.data["greenautarky_site"]["state"].get(rooms_sync.STATE_KEY)


async def test_malformed_default_areas_sweep_nothing_and_the_sync_succeeds(hass, monkeypatch):
    import homeassistant.components.onboarding.const as c

    monkeypatch.setattr(c, "DEFAULT_AREAS", ("living_room", "kitchen"))  # plain strings
    st = _seed(hass)
    _ha_onboarding_defaults(hass)
    _resident_began_the_wizard(st)
    resp = await _post(hass, ONE_ROOM)
    assert resp.status == 200 and _body(resp)["swept"] == 0
    assert _saved_ref_map(hass), "the ref map was not saved"


async def test_a_delete_that_raises_does_not_fail_the_sync(hass, monkeypatch):
    st = _seed(hass)
    _ha_onboarding_defaults(hass)
    _resident_began_the_wizard(st)
    reg = ar.async_get(hass)
    real = reg.async_delete
    calls = {"n": 0}

    def boom(area_id):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("registry busy")
        return real(area_id)

    monkeypatch.setattr(reg, "async_delete", boom)
    resp = await _post(hass, ONE_ROOM)
    assert resp.status == 200 and _body(resp)["swept"] == 2   # the other two went
    assert _saved_ref_map(hass)


async def test_unreadable_default_names_sweep_nothing_and_the_ref_map_is_saved(hass, monkeypatch):
    async def boom(_hass):
        raise KeyError("component.onboarding.area.kitchen")

    monkeypatch.setattr(rooms_sync, "_default_area_names", boom)
    st = _seed(hass)
    _ha_onboarding_defaults(hass)
    _resident_began_the_wizard(st)
    resp = await _post(hass, ONE_ROOM)
    assert resp.status == 200 and _body(resp)["swept"] == 0
    assert _saved_ref_map(hass)


async def test_a_failed_sweep_then_a_retry_makes_no_duplicates(hass, monkeypatch):
    async def boom(_hass):
        raise KeyError("x")

    real = rooms_sync._default_area_names
    monkeypatch.setattr(rooms_sync, "_default_area_names", boom)
    _seed(hass)
    await _post(hass, ONE_ROOM)
    monkeypatch.setattr(rooms_sync, "_default_area_names", real)
    await _post(hass, ONE_ROOM)
    names = [a.name for a in ar.async_get(hass).async_list_areas()]
    assert names.count("Bad") == 1
