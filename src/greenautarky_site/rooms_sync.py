"""Take a room list from GACI and make it real in Home Assistant.

The installer enters the flat's rooms in the GACI app during installation, before
anyone has onboarded. Until now those rooms lived only in the cloud database, and
a separate GitHub workflow SSHed into the device as root to materialise them.
This is that step, done from inside Core instead.

WHY IN THE COMPONENT AND NOT IN ga_manager
------------------------------------------
ga_manager owns the job plumbing and would be the obvious home, but it cannot do
the write. It holds no long-lived owner token — ``set_ha_location`` writes
``configuration.yaml`` and restarts Core precisely because of that — and the area
registry has no YAML equivalent; it is WebSocket-only. Hand-writing
``.storage/core.area_registry`` under a running Core is not an option either:
Core holds the registry in memory and flushes it lazily, so a hand-written file
is silently overwritten.

Only in-process code has the registries without a token. That is here.

The call arrives from ga_manager through Supervisor's ``/core/api/…`` proxy,
which authenticates as Supervisor — so this is a normal ``requires_auth = True``
view and no unauthenticated surface is added.

WHAT DOES NOT HAPPEN HERE
-------------------------
No pseudonym. ``area_ref`` is ``sha256(salt + area_id)`` and the salt lives in
ga_manager's add-on volume, which this container cannot read. That is deliberate,
not an obstacle: this view returns the plain ``area_id``, ga_manager converts it
to ``area_ref`` with its own salt, and the plain value never leaves the device.

IDENTITY AND TYPE ARE TWO FIELDS, NOT ONE
-----------------------------------------
``ref`` identifies the room, ``kind`` classifies it. They used to be one field
(``type``), used verbatim as the ``area_id`` — which cannot express a flat with
two bedrooms: the second room matched the first one by id and swallowed it,
devices and all. So:

``ref``   a stable, opaque, never-reused key from GACI's own database. It
          becomes the ``area_id`` wherever this handler creates the area, and
          because HA fixes an id at creation and keeps it through every rename,
          ``ref == area_id`` from then on. That makes the ref map a cache
          rather than a source of truth: lose it and a re-sync still finds its
          rooms.

          Where the area ALREADY existed — device placement creates areas too,
          under ``id = slug(name)`` — the id cannot be moved onto the ref, so
          the ref is recorded as an ALIAS on that area instead (see
          ``_remember_ref``). Identity is still the ref and still lives in the
          registry rather than in this component's store; it is just read from
          one of two places.
``kind``  a catalogue room type, written as an HA LABEL. The resident may
          remove it; ga_manager then reports ``area_kind=custom``, which is the
          honest answer. The pinned catalogue itself stays in ga_manager
          (``ha_areas.CATALOGUE``) — one source of truth, not copied here.

``type`` is still accepted from older GACI builds and means ref AND kind at
once, which is exactly what it did before. Nothing that works today breaks.

MERGE IS THE ONLY MODE
----------------------
GACI owns the rooms at installation; the resident owns them afterwards. A
``replace`` mode would be a way to delete a resident's rooms from the cloud, so
it does not exist. A request asking for one is refused rather than silently
downgraded.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import Any

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import label_registry as lr
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util
from homeassistant.util import slugify

from .const import DOMAIN
from .store import _get_state, _get_store

_LOGGER = logging.getLogger(__name__)

# A ref becomes an area_id and a kind becomes a label_id, so both must look
# like a slug HA would have produced itself.
_SLUG_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")

# Zigbee IEEE address as it appears in a device registry identifier.
_IEEE_RE = re.compile(r"0x[0-9a-fA-F]{16}")

MAX_ROOMS = 64
MAX_MEMBERS_PER_ROOM = 128

# state key: {area_id: name GACI installed}. Lets a later sync report that the
# resident has renamed a room WITHOUT the new name ever leaving the device.
STATE_KEY = "rooms_sync_installed_names"

# PENDING MEMBERS (Odoo #2325)
# ---------------------------
# A member whose IEEE is not in the device registry yet used to be reported in
# `members_unknown` and then forgotten, while the job read "succeeded". After a
# gateway replacement with a Zigbee restore, or for a sensor placed in the app
# before its interview, the room stayed empty for good: no heating plan, no
# radiator_data.
#
# state key: {ieee: {"area_id": str, "since": ISO timestamp}}. Persisted in the
# component's own Store, so a Core restart does not lose it. The area_id is the
# PLAIN id and never leaves the device (the same rule as the sync response).
PENDING_KEY = "rooms_pending_members"

# A pending member is NOT held forever: a sensor that never joins is a defect to
# look at, not a promise to keep. 30 days outlasts a gateway swap, a delayed
# delivery and a sensor that waits for a battery, and is short enough that a
# typo in an installer's list does not sit in the store for the life of the
# device. Expiry is logged at WARNING and counted in the sync response.
PENDING_TTL = timedelta(days=30)
MAX_PENDING = 256
_PENDING_SWEEP_EVERY = timedelta(hours=6)

# Only a full 16-hex-digit address can ever match a registry entry, so only
# that is worth holding. Anything else is reported as `dropped`, not parked.
_FULL_IEEE_RE = re.compile(r"^0x[0-9a-f]{16}$")

# Devices placed late in this process whose entities did not exist yet at that
# moment, so the name could not be derived. In memory on purpose: a missing name
# is cosmetic, a missing room is not, and only the room is persisted.
_LATE_NAMING = "rooms_late_naming"


def _norm(name: str) -> str:
    return " ".join(str(name).split()).casefold()


def _seed_name(slug: str) -> str:
    """The name whose slug IS the slug — "room_1a4" -> "Room 1A4".

    Home Assistant will not let a caller choose an id: it slugifies whatever
    name it is given. So the object is created under a name that slugifies to
    the value we want, then renamed. The id is fixed at creation and survives
    every rename, so both properties hold at once — the machine keeps the slug
    it needs, the human sees the word they chose.

    Used for AREAS (seed "Room 1A4" -> id `room_1a4` -> rename "Wohnzimmer")
    and for LABELS alike (seed "Bedroom" -> id `bedroom` -> rename
    "Schlafzimmer"), because both registries share the id-generation base class.
    """
    return slug.replace("_", " ").title()


def _ieee_index(hass: HomeAssistant) -> dict[str, str]:
    """{ieee (lowercase): HA device_id} for every Zigbee device in the registry."""
    out: dict[str, str] = {}
    for device in dr.async_get(hass).devices.values():
        for pair in device.identifiers:
            # Identifiers are (domain, value) tuples. Scan the whole pair rather
            # than assuming a domain, so a future integration rename does not
            # silently unmap every device.
            match = _IEEE_RE.search(" ".join(str(p) for p in pair))
            if match:
                out[match.group(0).lower()] = device.id
                break
    return out


#: A device name that is nothing but its radio address. Home Assistant shows
#: this wherever the device appears — chart legends, tiles, more-info — because
#: zigbee2mqtt names a device after its IEEE address and nothing renames it.
_RAW_NAME_RE = re.compile(r"^0x[0-9a-f]{12,16}$", re.I)

#: What a device IS, derived from what it CAN DO rather than from its model.
#:
#: A model table would be wrong on the day a different valve is sourced, and
#: wrong silently — the name would simply stay a radio address again. Reading
#: the entity domains the device actually exposes keeps working across
#: hardware, which is the whole point of naming from capability.
_KIND_BY_CAPABILITY: tuple[tuple[str, frozenset[str]], ...] = (
    ("Thermostat", frozenset({"climate"})),
    ("Klimasensor", frozenset({"sensor.humidity"})),
    ("Temperatursensor", frozenset({"sensor.temperature"})),
)


def _device_capabilities(hass: HomeAssistant, device_id: str) -> set[str]:
    """The coarse capabilities of a device: entity domains, plus the two
    sensor classes that tell a climate sensor from any other sensor."""
    caps: set[str] = set()
    for entry in er.async_entries_for_device(
        er.async_get(hass), device_id, include_disabled_entities=True
    ):
        caps.add(entry.domain)
        if entry.domain == "sensor":
            klass = entry.original_device_class or entry.device_class
            if klass in ("temperature", "humidity"):
                caps.add(f"sensor.{klass}")
    return caps


def _kind_for(hass: HomeAssistant, device_id: str) -> str | None:
    caps = _device_capabilities(hass, device_id)
    for label, needed in _KIND_BY_CAPABILITY:
        if needed <= caps:
            return label
    return None


def _name_device_if_unnamed(
    hass: HomeAssistant,
    dev_reg: dr.DeviceRegistry,
    device_id: str,
    area_id: str,
    taken: set[str],
) -> str | None:
    """Give a device a name a resident can read, once, when it has none.

    Returns the name assigned, or None when nothing was changed.

    THE RULE THAT MATTERS: a name a human chose is never touched. Only a device
    still carrying its raw radio address is renamed, and `name_by_user` being
    set at all is taken as "a human decided this" — including when they typed
    something that looks like an address.

    Numbering is per area, so a room with two valves reads "Thermostat 1" and
    "Thermostat 2" rather than one name twice. The room itself is not repeated
    in the name: the device is already IN the room, and a chart in that room
    labelled "Thermostat Wohnzimmer (Wohnzimmer)" says the word twice.
    """
    device = dev_reg.async_get(device_id)
    if device is None or device.name_by_user:
        return None
    if not _RAW_NAME_RE.match(str(device.name or "").strip()):
        return None
    kind = _kind_for(hass, device_id)
    if kind is None:
        return None

    n = 1
    while f"{kind} {n}" in taken:
        n += 1
    chosen = f"{kind} {n}"
    dev_reg.async_update_device(device_id, name_by_user=chosen)
    taken.add(chosen)
    return chosen


def _names_in_area(dev_reg: dr.DeviceRegistry, area_id: str) -> set[str]:
    """Names already in use in this area, so numbering does not collide."""
    return {
        str(d.name_by_user or d.name or "").strip()
        for d in dev_reg.devices.values()
        if d.area_id == area_id
    }


def _find_area(registry: ar.AreaRegistry, ref: str | None):
    """Match an existing area BY REF ONLY. No name fallback.

    The name fallback used to be how the device-seeded defaults were adopted,
    back when the id was the room type and therefore predictable. With an
    opaque ref it does the opposite of its job: it matches on whatever the
    installer happened to type, so a room's identity depends on whether that
    text collides with a seeded name. Measured against the seeded defaults, a
    two-room sync produced one clean room, one room stuck on the old id, and
    two orphans.

    The seeded defaults are handled where they belong instead — see
    ``_sweep_unclaimed`` — and identity now comes from one place only.

    TWO REF LOOKUPS, STILL ONE IDENTITY
    -----------------------------------
    ``ref == area_id`` is the normal case and stays first. The second lookup is
    the ALIAS, and it is not the name fallback wearing a hat: an alias is only
    ever on an area because a previous run of THIS handler wrote it there (see
    ``_remember_ref``) for a room whose area already existed under an id Home
    Assistant will not change. It is a mapping this code recorded, keyed on the
    ref — not a guess at what the installer typed — so it cannot make a room's
    identity depend on its display name, which is the whole reason the name
    fallback went.

    Raises ValueError when the ref is recorded on more than one area: that is
    ambiguous rather than merely unknown, and guessing is how the removed
    fallback produced orphans.
    """
    if not ref:
        return None, None
    existing = registry.async_get_area(ref)
    if existing is not None:
        return existing, "id"
    by_alias = list(registry.async_get_areas_by_alias(ref))
    if len(by_alias) > 1:
        # Ids stay out of the message — for a resident-created room the id IS
        # their room name, and this string travels off the device.
        _LOGGER.error("rooms-sync: ref %r is on areas %s", ref,
                      ", ".join(sorted(a.id for a in by_alias)))
        raise ValueError(
            f"ref {ref!r} is recorded on {len(by_alias)} areas — ambiguous"
        )
    if by_alias:
        return by_alias[0], "ref_alias"
    return None, None


def _remember_ref(registry: ar.AreaRegistry, area, ref: str | None):
    """Write ``ref`` onto ``area`` as an alias, when the id could not carry it.

    Home Assistant fixes an ``area_id`` at creation and offers no way to change
    it — ``async_update`` has no ``id`` parameter — so an area that already
    exists under a slug id can never be re-keyed onto GACI's ref. Without a
    second place to write the ref down, every later sync looks for a room it
    cannot find by id and builds a duplicate beside it. That is not a
    hypothetical: the ``created`` branch below used to WARN about exactly this
    and then leave it broken.

    The alias registry is that second place, and it is the right one. It lives
    in ``core.area_registry`` next to the id, so it survives a restart and a
    reset of this component's store; Home Assistant indexes it
    (``async_get_areas_by_alias``) using its OWN name normalisation, so no copy
    of that rule lives here; and aliases carry no uniqueness constraint, so
    recording one cannot raise.

    A no-op when the id already IS the ref, which is the normal case — a room
    that does not need the alias does not get one.
    """
    if not ref or area.id == ref or ref in area.aliases:
        return area
    _LOGGER.info(
        "rooms-sync: area %s cannot carry ref %r as its id (ids are immutable) "
        "— recording the ref as an alias so the next sync finds this room",
        area.id, ref,
    )
    return registry.async_update(area.id, aliases=set(area.aliases) | {ref})


def _find_by_installed_name(registry: ar.AreaRegistry, installed: dict[str, str],
                            name: str, claimed: set[str]):
    """The area THIS handler installed under ``name``, when nothing else matched.

    Reached only after the ref (id or alias) and the CURRENT name both missed.
    That is exactly the room a resident renamed: Home Assistant kept its id, the
    ref map below still says which name we installed it under, and nothing else
    knows it any more. Without this the sync built a second area beside it —
    seen on a field device (Odoo #1336): ``badezimmer`` renamed "WC",
    ``badezimmer_2`` created, the sensors moved, the heating plan stranded.

    This is not the name fallback ``_find_area`` dropped. It matches on a record
    this handler wrote (``installed``: area_id -> the name it installed), not on
    whatever text happens to be on an area now, so a room's identity still never
    depends on what a resident typed.

    Only areas that still exist and that no other room took in this request are
    candidates. More than one is ambiguous — the trace a device already split by
    the bug carries — and raises rather than guessing, because guessing is how
    the split happened.
    """
    wanted = _norm(name)
    hits = [registry.async_get_area(area_id) for area_id, installed_as in installed.items()
            if _norm(installed_as) == wanted and area_id not in claimed]
    hits = [a for a in hits if a is not None]
    if len(hits) > 1:
        _LOGGER.error("rooms-sync: %d installed areas were installed as %r: %s",
                      len(hits), name, ", ".join(sorted(a.id for a in hits)))
        raise ValueError(
            f"{len(hits)} areas were installed under this room's name — ambiguous; "
            "merge them by hand (Odoo #1336 runbook) before the next sync"
        )
    return hits[0] if hits else None


def _rename(registry: ar.AreaRegistry, area, name: str):
    """Rename ``area`` to ``name``; keep the room when the name is taken.

    ``async_update`` enforces the same unique-name rule as ``async_create`` and
    raises the same ValueError. A display name is the least load-bearing thing
    about a room — the id, and the devices sitting in it, are what the heating
    engine reads — so a name clash must cost the name, never the room.

    Returns ``(area, conflict)``; ``conflict`` is None when the rename stuck.
    """
    if area.name == name:
        return area, None
    try:
        return registry.async_update(area.id, name=name), None
    except ValueError as exc:
        _LOGGER.warning(
            "rooms-sync: area %s keeps its current name (%s)", area.id, exc)
        return area, str(exc)


def _ensure_kind_label(hass: HomeAssistant, kind: str) -> str | None:
    """The label whose ``label_id`` is ``kind``, created if it is missing.

    ga_manager matches ``label_id`` against its pinned catalogue, so the id is
    the load-bearing half; the label's NAME is only what the resident reads and
    may be given in their language via ``kind_name``.

    Returns None if HA would not give us the id we need — the room is still
    correct, it simply reports as ``custom`` until someone labels it by hand.
    """
    registry = lr.async_get(hass)
    existing = registry.async_get_label(kind)
    if existing is not None:
        return existing.label_id
    try:
        label = registry.async_create(_seed_name(kind))
    except ValueError as exc:
        # A label already carries that display name under a different id.
        _LOGGER.warning("rooms-sync: cannot create label %r (%s)", kind, exc)
        return None
    if label.label_id != kind:
        _LOGGER.warning(
            "rooms-sync: wanted label_id %r but Home Assistant assigned %r — "
            "rooms carrying it will report as 'custom'", kind, label.label_id,
        )
        return None
    return label.label_id


#: Areas created by HA's onboarding in one loop are created within milliseconds of
#: each other. Recognised defaults must have at least one sibling this close.
_DEFAULT_AREA_CLUSTER_S = 10


async def _default_area_names(hass: HomeAssistant) -> dict[str, str]:
    """``{casefolded default name: default icon}`` of HA's onboarding areas.

    Read from Home Assistant's own onboarding (its ``DEFAULT_AREAS`` and its
    translations, in the configured language plus English and German), never
    restated here. Empty when HA does not give them to us: then nothing is
    recognisable and the sweep does nothing (said loudly).
    """
    try:
        from homeassistant.components.onboarding.const import DEFAULT_AREAS
        from homeassistant.components.onboarding.const import DOMAIN as OB
        from homeassistant.helpers.translation import async_get_translations
    except ImportError:  # pragma: no cover - a Core without that module
        _LOGGER.warning("rooms-sync: cannot read HA's default areas - the sweep does nothing")
        return {}
    names: dict[str, str] = {}
    for lang in dict.fromkeys((hass.config.language, "en", "de")):
        try:
            tr = await async_get_translations(hass, lang, "area", {OB})
        except Exception:
            continue
        for area in DEFAULT_AREAS:
            # 2025.11 ships plain strings, 2026.2 DefaultArea(key, icon); anything
            # else is not understood and recognises nothing.
            key = getattr(area, "key", None)
            icon = getattr(area, "icon", None)
            if not isinstance(key, str) or not isinstance(icon, str):
                continue
            name = tr.get(f"component.{OB}.area.{key}")
            if name:
                names[name.casefold()] = icon
    return names


def _is_untouched_default(area, names: dict[str, str]) -> bool:
    """HA onboarding's own area, never touched since: by its fingerprints.

    * the NAME is one of the onboarding's default names (a renamed default is the
      resident's now);
    * the ID is the one HA derives from that name (a rename keeps the old id and
      so no longer matches);
    * ``modified_at`` is ``created_at`` within 2 s (nobody edited it), and the icon is
      the onboarding's own or none.
    """
    icon = names.get(area.name.casefold())
    if icon is None:
        return False
    slug = slugify(area.name)
    if area.id != slug and not re.fullmatch(re.escape(slug) + r"_\d+", area.id):
        return False
    # HA stamps the two fields with separate clock reads, so a fresh area differs
    # by microseconds; a real edit comes later.
    if (area.modified_at - area.created_at).total_seconds() > 2:
        return False
    if area.aliases or area.labels or area.floor_id or area.picture:
        return False  # somebody dressed it up: it is theirs
    if area.humidity_entity_id or area.temperature_entity_id:
        return False
    return area.icon in (None, icon)


#: "No resident exists yet": the sweep needs no time anchor then.
_NO_RESIDENT = object()


def _wizard_started_at(state: Any) -> Any:
    """The sweep's time anchor: ``_NO_RESIDENT``, a datetime, or None (unknown).

    * No consent recorded AND the wizard not completed: no resident exists, so
      there cannot be a resident's room, and the installer's rooms - which arrive
      before the wizard - sweep the leftover defaults as they always did
      (``_NO_RESIDENT``: no time limit, every other check still applies).
    * A consent is recorded: the earliest one is when the resident began; only
      areas created BEFORE it can be provisioning-era (the resident has no
      account, and cannot create a room, earlier; a reset clears the consents,
      so the next resident gets a new anchor).
    * Anything else - the store is not what we expect, consents unreadable,
      "completed" with no consent on record - is unknown: None, nothing is swept.
    HA's onboarding store has no timestamps and the owner's refresh tokens are
    pruned, so neither could serve as an anchor.
    """
    if not isinstance(state, dict):
        return None
    consents = state.get("consents")
    if consents is None or consents == {}:
        return None if state.get("completed") else _NO_RESIDENT
    if not isinstance(consents, dict):
        return None
    stamps: list[datetime] = []
    for rec in consents.values():
        try:
            stamps.append(datetime.fromisoformat(str(rec["accepted_at"])))
        except (KeyError, TypeError, ValueError):
            return None  # a consent we cannot date: do not guess
    return min(stamps) if stamps else None


async def _safe_sweep(hass: HomeAssistant, claimed: set[str], state: dict[str, Any]) -> list[str]:
    """The sweep is housekeeping: whatever goes wrong in it, the sync still succeeds.

    Any exception means "swept nothing so far, log a warning"; the caller then
    saves the ref map and answers as usual (a 500 here lost the ref map and made
    the next sync a first sync again).
    """
    try:
        return await _sweep_unclaimed(hass, claimed, _wizard_started_at(state))
    except Exception as exc:
        _LOGGER.warning("rooms-sync: the first-sync sweep failed and was skipped: %s", exc, exc_info=True)
        return []


async def _sweep_unclaimed(
    hass: HomeAssistant, claimed: set[str], wizard_started: Any = None
) -> list[str]:
    """Delete the leftovers of Home Assistant's onboarding - FIRST SYNC ONLY.

    WHAT IT WAS FOR. Home Assistant's own onboarding creates Living Room /
    Kitchen / Bedroom when the owner account is made
    (``components/onboarding/views.py``), and that cannot be switched off. Under
    ref-only matching they are never adopted, so without this they linger
    forever as empty English rooms in a German product (measured on a reflashed
    bench device, 2026-08-25: three areas, ids = the English slugs, created in the
    same second).

    WHAT IT USED TO GET WRONG (Odoo #1040). It deleted EVERY empty area the
    payload did not claim, on the reasoning that on a first sync "no resident
    exists yet". A resident can create rooms before the device gets its first
    GA sync (a one-room delta, a late sync), and those empty rooms were deleted.

    WHAT IT DOES NOW. It deletes only areas that are provably not the
    resident's: HA's onboarding defaults, recognised by their fingerprints
    (``_is_untouched_default``) and by being one of a group created together
    (at least two recognised areas within ``_DEFAULT_AREA_CLUSTER_S`` of each
    other - a single "Kitchen" a resident typed in later has no such sibling),
    and only while empty (no device, no entity). Everything else stays, also on a
    first sync. If HA's defaults cannot be read, or the wizard start is unknown
    (the time anchor, see ``_wizard_started_at``: before any resident exists no
    limit; once a consent is recorded an area counts only if it was created BEFORE it), nothing is recognised and
    nothing is deleted. GA's own German seed qualifies the same way: it is made at
    the boot of a fresh or wiped site, before any wizard. A batch of default-named
    rooms made by an installer before the hand-over looks the same and is swept:
    a documented limit. Rooms GA created earlier are not recorded anywhere before
    the first sync (the ref map is empty by definition), so there is nothing
    reliable to sweep there; a later sync never sweeps
    (``test_a_later_sync_does_not_sweep_a_room_the_resident_created``).

    It is NOT ``replace``, and it still runs AFTER the new rooms exist, so the
    registry is never empty and ``site_defaults`` cannot re-seed into the gap.
    The same holds after a reflash, which is why the recovery path cleans up too.
    """
    if wizard_started is None:
        _LOGGER.info("rooms-sync: the wizard state is unknown - nothing can be proven, sweeping nothing")
        return []
    names = await _default_area_names(hass)
    if not names:
        return []
    area_reg = ar.async_get(hass)
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    recognised = [
        a for a in area_reg.async_list_areas()
        if _is_untouched_default(a, names)
        and (wizard_started is _NO_RESIDENT or a.created_at < wizard_started)
    ]
    swept: list[str] = []
    for area in recognised:
        if area.id in claimed:
            continue
        siblings = [
            o for o in recognised
            if o.id != area.id
            and abs((o.created_at - area.created_at).total_seconds()) <= _DEFAULT_AREA_CLUSTER_S
        ]
        if not siblings:
            continue  # a lone default-named area is the resident's until proven otherwise
        if dr.async_entries_for_area(dev_reg, area.id):
            continue
        if er.async_entries_for_area(ent_reg, area.id):
            continue
        try:
            area_reg.async_delete(area.id)
        except Exception as exc:
            _LOGGER.warning("rooms-sync: could not delete leftover area %s: %s", area.id, exc)
            continue
        swept.append(area.id)
    if swept:
        _LOGGER.info("rooms-sync: swept %d leftover default area(s): %s",
                     len(swept), ", ".join(swept))
    return swept


# ─── pending members (Odoo #2325) ───────────────────────────────────────


def _pending_map(state: dict[str, Any]) -> dict[str, dict[str, str]]:
    """The pending map from state, tolerant of a missing or damaged value."""
    value = state.get(PENDING_KEY)
    if not isinstance(value, dict):
        value = {}
        state[PENDING_KEY] = value
    return value


def _parse_since(value: Any) -> datetime | None:
    try:
        return dt_util.parse_datetime(str(value))
    except (ValueError, TypeError):
        return None


def _expire_pending(state: dict[str, Any], now: datetime) -> list[str]:
    """Drop entries older than PENDING_TTL (or with an unreadable timestamp).

    LOUD: one WARNING per expired member. A member that never joined within the
    window means a sensor that is not in the flat or a wrong address, and the
    log line is where an operator finds out. An unreadable `since` expires the
    entry too, because an entry that can never age out is exactly the silent
    forever-pending this exists to prevent.
    """
    pending = _pending_map(state)
    expired = []
    for ieee, entry in list(pending.items()):
        since = _parse_since(entry.get("since")) if isinstance(entry, dict) else None
        if since is None or now - since > PENDING_TTL:
            expired.append(ieee)
            del pending[ieee]
            _LOGGER.warning(
                "rooms-sync: pending member %s expired after %d days without "
                "appearing in the device registry; it was never placed",
                ieee, PENDING_TTL.days)
    return expired


def _place_pending(
    hass: HomeAssistant,
    state: dict[str, Any],
    only_device_id: str | None = None,
) -> int:
    """Place pending members whose device is now in the registry.

    THE RULE: only a device that has NO area is placed. A device that already
    has one was put there by a resident (or by a later sync), and the resident
    owns the flat after installation — the pending entry is dropped, never
    applied over it. Returns the number placed. Does not save; the caller does.
    """
    pending = _pending_map(state)
    if not pending:
        return 0
    dev_reg = dr.async_get(hass)
    area_reg = ar.async_get(hass)
    by_ieee = _ieee_index(hass)
    placed = 0
    for ieee, entry in list(pending.items()):
        device_id = by_ieee.get(ieee)
        if device_id is None or (only_device_id and device_id != only_device_id):
            continue
        device = dev_reg.async_get(device_id)
        area_id = entry.get("area_id") if isinstance(entry, dict) else None
        del pending[ieee]
        if device is None:
            continue
        if device.area_id is not None:
            _LOGGER.info(
                "rooms-sync: pending member %s already has an area; left where "
                "it is", ieee)
            continue
        if not area_id or area_reg.async_get_area(area_id) is None:
            _LOGGER.warning(
                "rooms-sync: pending member %s joined but its room no longer "
                "exists; not placed", ieee)
            continue
        dev_reg.async_update_device(device_id, area_id=area_id)
        placed += 1
        taken = _names_in_area(dev_reg, area_id)
        if not _name_device_if_unnamed(hass, dev_reg, device_id, area_id, taken):
            # Entities may not exist yet; the entity listener names it later.
            hass.data.setdefault(DOMAIN, {}).setdefault(_LATE_NAMING, set()).add(
                device_id)
        _LOGGER.info("rooms-sync: pending member %s placed on arrival", ieee)
    return placed


def _save_soon(hass: HomeAssistant, state: dict[str, Any]) -> None:
    hass.async_create_task(_get_store(hass).async_save(state))


def _reconcile_pending(hass: HomeAssistant, only_device_id: str | None = None) -> None:
    """Expire old entries, place the ones that arrived, save if anything moved."""
    state = _get_state(hass)
    if not _pending_map(state):
        return
    before = len(_pending_map(state))
    expired = _expire_pending(state, dt_util.utcnow())
    placed = _place_pending(hass, state, only_device_id)
    if expired or placed or len(_pending_map(state)) != before:
        _save_soon(hass, state)


def async_setup_pending_members(hass: HomeAssistant) -> None:
    """Wire the listeners that make a late join land in its room.

    * device registry created/updated -> place that device if it is pending;
    * entity registry created -> give a late-placed device its name once its
      entities exist;
    * once now and every few hours -> expire old entries and catch up on devices
      that appeared while nobody listened (Core restart, missed event).
    """

    @callback
    def _on_device(event: Event) -> None:
        if event.data.get("action") not in ("create", "update"):
            return
        data = hass.data.get(DOMAIN)
        if not data or not data.get("state", {}).get(PENDING_KEY):
            return
        _reconcile_pending(hass, event.data.get("device_id"))

    @callback
    def _on_entity(event: Event) -> None:
        if event.data.get("action") != "create":
            return
        late: set[str] | None = hass.data.get(DOMAIN, {}).get(_LATE_NAMING)
        if not late:
            return
        entry = er.async_get(hass).async_get(event.data.get("entity_id", ""))
        device_id = entry.device_id if entry else None
        if device_id not in late:
            return
        dev_reg = dr.async_get(hass)
        device = dev_reg.async_get(device_id)
        if device is None or device.area_id is None:
            late.discard(device_id)
            return
        taken = _names_in_area(dev_reg, device.area_id)
        if _name_device_if_unnamed(hass, dev_reg, device_id, device.area_id, taken):
            late.discard(device_id)

    @callback
    def _sweep(_now: Any = None) -> None:
        _reconcile_pending(hass)

    unsubs = [
        hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, _on_device),
        hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, _on_entity),
        async_track_time_interval(hass, _sweep, _PENDING_SWEEP_EVERY),
    ]
    hass.data[DOMAIN]["rooms_pending_unsubs"] = unsubs
    # Catch up once now: a device may have appeared before this listener existed.
    _sweep()


class GARoomsPendingView(HomeAssistantView):
    """``GET /api/greenautarky_site/rooms/pending`` — what is still waiting.

    Pending members must be VISIBLE, not just held: an operator (and ga_manager)
    can read how many sensors are waiting for their device, since when, and
    when each one expires. Plain ``area_id`` as in the sync response; a caller
    that forwards it must pseudonymise first.
    """

    url = "/api/greenautarky_site/rooms/pending"
    name = "api:greenautarky_site:rooms_pending"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        state = _get_state(hass)
        expired = _expire_pending(state, dt_util.utcnow())
        if expired:
            await _get_store(hass).async_save(state)
        items = []
        for ieee, entry in sorted(_pending_map(state).items()):
            since = _parse_since(entry.get("since"))
            items.append({
                "ieee": ieee,
                "area_id": entry.get("area_id"),
                "since": entry.get("since"),
                "expires_at": (since + PENDING_TTL).isoformat() if since else None,
            })
        return self.json({
            "count": len(items),
            "ttl_days": PENDING_TTL.days,
            "expired": len(expired),
            "pending": items,
        })


class GARoomsSyncView(HomeAssistantView):
    """``POST /api/greenautarky_site/rooms/sync`` — create rooms, place devices.

    Body::

        {"rooms": [{"name": "Wohnzimmer",
                    "type": "living_room",          # optional but wanted
                    "members": ["0x00158d000abcd001"]}]}

    Idempotent: running it twice changes nothing the second time. That matters
    because it runs again on every follow-up visit, and because a reflashed
    device needs a re-sync — it has lost its areas, so this is the recovery path
    as well as the install path.
    """

    url = "/api/greenautarky_site/rooms/sync"
    name = "api:greenautarky_site:rooms_sync"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]

        try:
            body = await request.json()
        except ValueError:
            return self.json({"message": "body is not JSON"}, status_code=400)

        mode = body.get("mode", "merge")
        if mode != "merge":
            # Refused, not downgraded: a caller asking for `replace` believes it
            # can delete rooms, and quietly doing something else would leave it
            # believing that.
            return self.json(
                {"message": f"mode {mode!r} is not supported; merge is the only "
                            "mode — GACI owns rooms at installation, the resident "
                            "owns them afterwards"},
                status_code=400,
            )

        rooms = body.get("rooms")
        if not isinstance(rooms, list) or not rooms:
            return self.json({"message": "rooms must be a non-empty list"}, status_code=400)
        if len(rooms) > MAX_ROOMS:
            return self.json(
                {"message": f"{len(rooms)} rooms exceeds the limit of {MAX_ROOMS}"},
                status_code=400,
            )

        area_reg = ar.async_get(hass)
        dev_reg = dr.async_get(hass)
        by_ieee = _ieee_index(hass)

        state = _get_state(hass)
        installed: dict[str, str] = dict(state.get(STATE_KEY) or {})
        # Empty ref map == nobody has ever synced this device. That is the only
        # moment the sweep may run; see _sweep_unclaimed.
        first_sync = not installed
        # AREAS TAKEN DURING THIS RUN, and nothing else.
        #
        # This used to be seeded from `installed` — the ref map of EARLIER
        # syncs — while every reader treats it as "claimed in this sync". On a
        # flat installed by a pre-2.5.0 build (areas under name-derived ids,
        # no ref alias, ref map keyed on those ids) that made every room
        # collide with the area it had installed itself, and say so in words
        # that were not true of any of them. Measured on a canary on
        # 2026-09-15: 3 of 3 rooms failed on every re-sync, and the thermostats
        # in them never reached a room.
        #
        # The sweep reads this too, and is NOT affected: it runs only when
        # `first_sync` — i.e. only when `installed` is empty, which is exactly
        # when the old seeding contributed nothing. See _sweep_unclaimed.
        claimed: set[str] = set()
        # {area_id: the ref of the room that took it}, so a REAL collision can
        # name the room it collided with instead of gesturing at one.
        claimed_by: dict[str, str | None] = {}

        pending = _pending_map(state)
        now = dt_util.utcnow()
        expired = _expire_pending(state, now)
        # Entries NOT from this request must not be mistaken for it below.
        dropped_total = 0

        results: list[dict[str, Any]] = []
        failures = 0
        for entry in rooms:
            if not isinstance(entry, dict):
                return self.json({"message": "each room must be an object"}, status_code=400)

            name = str(entry.get("name") or "").strip()
            if not name:
                return self.json({"message": "every room needs a name"}, status_code=400)

            # `type` is the pre-2.5.0 field and meant ref AND kind at once.
            # Reading it as both is exactly what it used to do, so an older
            # GACI build keeps behaving identically.
            legacy = entry.get("type")
            ref = entry.get("ref", legacy)
            kind = entry.get("kind", legacy if "ref" not in entry else None)
            for field, value in (("ref", ref), ("kind", kind)):
                if value is None:
                    continue
                value = str(value).strip().lower()
                if not _SLUG_RE.match(value):
                    return self.json(
                        {"message": f"room {field} {value!r} is not a valid slug"},
                        status_code=400,
                    )
                if field == "ref":
                    ref = value
                else:
                    kind = value
            kind_name = str(entry.get("kind_name") or "").strip() or None

            members = entry.get("members") or []
            if not isinstance(members, list):
                return self.json({"message": "members must be a list"}, status_code=400)
            if len(members) > MAX_MEMBERS_PER_ROOM:
                return self.json(
                    {"message": f"room {name!r} has more than "
                                f"{MAX_MEMBERS_PER_ROOM} members"},
                    status_code=400,
                )

            # ONE ROOM MUST NOT FAIL THE FLAT. Everything below touches the
            # registries, and every registry write can raise. Without this try
            # block a single unmatchable room aborted the request at the first
            # raise — BEFORE the device placement further down — so the heating
            # engine found no valve in ANY room, because of one.
            try:
                area, matched_on = _find_area(area_reg, ref)
                created = area is None
                name_conflict = None

                if created:
                    # Home Assistant refuses a second area with the same
                    # normalised name and RAISES rather than returning, so ask
                    # first — with HA's own lookup, the very function its guard
                    # calls, so this answer cannot drift from the one it gives.
                    #
                    # This is not the name fallback `_find_area` dropped. It
                    # runs only after ref matching has already failed, and only
                    # over the set where the alternative is not "a separate
                    # room" but a raised ValueError: HA will not create a room
                    # under a name that is taken, now or ever. An area whose
                    # name IS the room's name is that room — it simply carries
                    # a slug id, because something other than this handler
                    # created it (device placement does).
                    holder = area_reg.async_get_area_by_name(name)
                    if holder is not None:
                        if holder.id in claimed:
                            # Two rooms cannot share a name in HA, so this is a
                            # real conflict in the payload — not something to
                            # settle by taking the room off the first one.
                            #
                            # The message says which request and which room,
                            # because the old one ("another room in this sync")
                            # was also what a re-sync of an installed flat got,
                            # where it was false and cost an hour. It carries
                            # only values GACI itself sent — the name it chose
                            # and the other room's opaque ref. The area_id goes
                            # to the log: for a resident-made room the id IS
                            # their room name and this string leaves the device.
                            _LOGGER.error(
                                "rooms-sync: room %r (ref %r) wants the name held "
                                "by area %s, which room %r already took in this "
                                "request", name, ref, holder.id,
                                claimed_by.get(holder.id),
                            )
                            raise ValueError(
                                f"the name {name!r} was already taken in this "
                                f"request by the room with ref "
                                f"{claimed_by.get(holder.id)!r}; two rooms cannot "
                                "share a name in Home Assistant"
                            )
                        # An area this handler did not create, holding this
                        # room's name. Said out loud with what was actually
                        # found, because the same input used to raise: no ref
                        # this handler could match, and — when an older build
                        # installed this flat — already in the ref map under
                        # its own id. Stating the alias set rather than
                        # asserting it is empty: adoption is also reached when
                        # the area carries aliases that are simply not this ref.
                        _LOGGER.info(
                            "rooms-sync: adopting area %s for ref %r — it holds "
                            "this room's name, its aliases are %s, and it %s. "
                            "Recording the ref now so the next sync matches on it.",
                            holder.id, ref, sorted(holder.aliases) or "empty",
                            "was already installed by an earlier sync"
                            if holder.id in installed else
                            "was created outside this handler (device placement)",
                        )
                        area = _remember_ref(area_reg, holder, ref)
                        created, matched_on = False, "adopted_name"
                    elif (ours := _find_by_installed_name(
                            area_reg, installed, name, claimed)) is not None:
                        # The resident renamed a room this handler installed.
                        # Keep their name (renamed_by_resident reports it
                        # below) and write the ref down, so from the next sync
                        # on the room is found by ref and this path is not
                        # needed again.
                        _LOGGER.info(
                            "rooms-sync: area %s was installed under this room's "
                            "name and has been renamed since — adopting it for "
                            "ref %r instead of creating a duplicate", ours.id, ref)
                        area = _remember_ref(area_reg, ours, ref)
                        created, matched_on = False, "installed_name"
                    else:
                        # Seeded under a name that slugifies to the ref, then
                        # renamed.
                        area = area_reg.async_create(_seed_name(ref) if ref else name)
                        area, name_conflict = _rename(area_reg, area, name)
                        # HA appends `_2` when the id it derives is taken, so
                        # the ref may not address the room. That used to be a
                        # warning about corruption it then left in place; now
                        # the ref is written where the next sync looks.
                        area = _remember_ref(area_reg, area, ref)

                renamed_by_resident = False
                if not created:
                    previous = installed.get(area.id)
                    if previous is not None and _norm(previous) != _norm(area.name):
                        # The resident renamed it. Report THAT, never the new
                        # name — one bit, no content.
                        renamed_by_resident = True
                    elif previous is None and _norm(area.name) != _norm(name):
                        # Our own area, but the ref map is gone — the store was
                        # reset while the registry survived. Because ref ==
                        # area_id the room is still identifiable, so re-adopt it
                        # rather than building a duplicate next to it. This is
                        # the self-healing half of using the ref as the id.
                        area, name_conflict = _rename(area_reg, area, name)

                # The kind rides as a LABEL, so the id stays pure identity.
                kind_applied = None
                if kind:
                    label_id = _ensure_kind_label(hass, kind)
                    if label_id is not None:
                        if kind_name and (lab := lr.async_get(hass).async_get_label(label_id)) \
                                and lab.name != kind_name:
                            try:
                                lr.async_get(hass).async_update(label_id, name=kind_name)
                            except ValueError as exc:
                                # Same unique-name rule as areas. A label's
                                # display name is cosmetic; the room is not.
                                _LOGGER.warning(
                                    "rooms-sync: label %s keeps its current name (%s)",
                                    label_id, exc)
                        if label_id not in area.labels:
                            area = area_reg.async_update(
                                area.id, labels=set(area.labels) | {label_id})
                        kind_applied = label_id

                installed[area.id] = name
                claimed.add(area.id)
                claimed_by[area.id] = ref

                assigned, unknown, held, dropped = 0, [], [], []
                # Names already in this room, so two valves do not both become
                # "Thermostat 1".
                taken = _names_in_area(dev_reg, area.id)
                named = 0
                for raw in members:
                    ieee = str(raw).strip().lower()
                    device_id = by_ieee.get(ieee)
                    if device_id is None:
                        # Almost always "not interviewed yet" rather than an
                        # error: the sensor has not appeared in the device
                        # registry. It is HELD, not forgotten: it is placed
                        # when the device appears (see async_setup_pending_
                        # members), and counted so the caller sees a partial
                        # result instead of a bare success.
                        unknown.append(ieee)
                        if (
                            _FULL_IEEE_RE.match(ieee)
                            and (ieee in pending or len(pending) < MAX_PENDING)
                        ):
                            old = pending.get(ieee)
                            pending[ieee] = {
                                "area_id": area.id,
                                # An unchanged entry keeps its age, so a
                                # redelivery loop cannot keep it alive forever.
                                "since": (old or {}).get("since") or now.isoformat(),
                            }
                            held.append(ieee)
                        else:
                            dropped.append(ieee)
                            dropped_total += 1
                            _LOGGER.warning(
                                "rooms-sync: member %r cannot be held (not a "
                                "full Zigbee IEEE, or the pending list is "
                                "full); it will not be placed", ieee)
                        continue
                    pending.pop(ieee, None)
                    dev_reg.async_update_device(device_id, area_id=area.id)
                    assigned += 1
                    # Placement is the moment the name can be derived: the room
                    # is known and the device's entities exist. Before it there
                    # is nothing to derive from, and afterwards nobody looks
                    # again — which is why every device kept its radio address.
                    if _name_device_if_unnamed(hass, dev_reg, device_id, area.id, taken):
                        named += 1

                results.append({
                    "name": name,
                    "ref": ref,
                    "kind": kind_applied,
                    # Kept so a pre-2.5.0 GACI reads what it always read.
                    "type": ref,
                    # PLAIN area_id on purpose: ga_manager turns it into
                    # area_ref with its own salt before anything leaves the
                    # device.
                    "area_id": area.id,
                    "ok": True,
                    "error": None,
                    "created": created,
                    "matched_on": matched_on,
                    "name_conflict": name_conflict,
                    "renamed_by_resident": renamed_by_resident,
                    "members_assigned": assigned,
                    # Legacy: everything not placed NOW (held + dropped).
                    "members_unknown": unknown,
                    # Held for placement on arrival (Odoo #2325).
                    "members_pending": held,
                    # Cannot be held: never placed unless the list is fixed.
                    "members_dropped": dropped,
                })
            except Exception as exc:  # broad ON PURPOSE — reported, not swallowed
                # Counted and named per room, so the answer can never read as a
                # bare success over a batch that did not fully apply.
                failures += 1
                _LOGGER.error("rooms-sync: room %r (ref %r) failed: %s",
                              name, ref, exc, exc_info=True)
                results.append({
                    "name": name,
                    "ref": ref,
                    "kind": None,
                    "type": ref,
                    "area_id": None,
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}",
                    "created": False,
                    "matched_on": None,
                    "name_conflict": None,
                    "renamed_by_resident": False,
                    "members_assigned": 0,
                    "members_unknown": [],
                    "members_pending": [],
                    "members_dropped": [],
                })

        # A failed room claimed no area, so an area that SHOULD have been
        # claimed can look unclaimed. Deleting on that picture is exactly the
        # mistake the sweep's three safety properties exist to prevent, so a
        # batch with any failure in it sweeps nothing.
        swept = await _safe_sweep(hass, claimed, state) if first_sync and not failures else []

        # Members from EARLIER syncs whose device has arrived since (a missed
        # event, or Core restarted in between).
        placed_late = _place_pending(hass, state)

        state[STATE_KEY] = installed
        await _get_store(hass).async_save(state)

        _LOGGER.info(
            "rooms-sync: %d room(s) — %d created, %d device(s) placed, %d pending, "
            "%d dropped, %d unclaimed area(s) swept, %d room(s) FAILED",
            len(results),
            sum(1 for r in results if r["created"]),
            sum(r["members_assigned"] for r in results),
            sum(len(r["members_pending"]) for r in results),
            dropped_total,
            len(swept),
            failures,
        )
        # `swept` carries plain area_ids, which for a resident-created room is
        # their room name. It stays a COUNT on the wire.
        payload = {
            "rooms": results,
            "swept": len(swept),
            "ok": failures == 0,
            "failed": failures,
            # Odoo #2325: the three numbers a caller needs to say "partial".
            # placed  — devices placed by this request (plus any that were
            #           already waiting from an earlier one and have arrived);
            # pending — members of THIS request held until their device joins;
            # dropped — members that cannot be held and will never be placed.
            # pending_total is the whole waiting list, expired what aged out.
            "placed": sum(r["members_assigned"] for r in results) + placed_late,
            "pending": sum(len(r["members_pending"]) for r in results),
            "dropped": dropped_total,
            "pending_total": len(pending),
            "expired": len(expired),
        }
        # 207 rather than 200 when a room failed: a caller that checks for 200
        # sees the difference, and one that only checks 2xx still finds `ok`
        # false and a non-zero `failed` in the body it already parses. What
        # must not happen is a bare 200 over a batch that did not fully apply —
        # the rooms that DID apply are applied, and that is a partial success,
        # not a success.
        return self.json(payload, status_code=200 if not failures else 207)
