"""Constants for greenautarky onboarding."""

DOMAIN = "greenautarky_site"
STORAGE_KEY = "greenautarky_site"
STORAGE_VERSION = 2

# Steps in the onboarding wizard
STEP_PIN = "pin"
STEP_ACCOUNT = "account"
STEP_GDPR = "gdpr"
STEP_TELEMETRY = "telemetry"
STEP_INFO = "info"
STEP_COMPLETE = "complete"

# Physical access PIN. v1.0.3 moves the PIN file from `/config/ga-onboarding-pin`
# (= top-level, readable by any addon with `map: [config:rw]`) to
# `.storage/greenautarky_secrets/onboarding_pin`. Same filesystem but in
# HA Core's private dir by convention. Matches the v1.0.1 console-login
# secret move; threat-model is consistent across both files now.
# The legacy path is kept so the migration can find + delete it.
PIN_FILE = ".storage/greenautarky_secrets/onboarding_pin"  # relative to hass.config.path()
PIN_FILE_LEGACY = "ga-onboarding-pin"  # v1.0.0..1.0.2 path — migrate + delete
PIN_MAX_DELAY = 3600  # 1 hour cap for exponential backoff

# Consent types and their current required versions.
# Bump the version number to trigger re-consent for all users.
CONSENT_TYPES: dict[str, int] = {
    "gdpr": 1,
}
# "ethernet" was a consent type until 2.17.0 (Odoo #2262): the wizard no longer
# asks. A stored ``consents.ethernet`` record is kept as history and ignored.
LEGACY_CONSENT_ISSUES: tuple[str, ...] = ("consent_outdated_ethernet",)
# Version of the Ethernet notice shown in Settings (Odoo #2226). NOT a consent
# type: it must never raise a repair issue or be required to finish the wizard.
# It is only the version written into ``consents.ethernet`` when the resident
# changes the switch; bump it together with the notice text.
ETHERNET_NOTICE_VERSION = 1

# Consents the wizard must hold before ``complete`` may close it (Odoo #1004).
# GDPR only: telemetry is not a versioned consent, and Ethernet is not asked in
# the wizard at all (fleet-manager decides, per device).
REQUIRED_FOR_COMPLETE: tuple[str, ...] = ("gdpr",)

# Human-readable titles for consent types (German)
CONSENT_TITLES: dict[str, str] = {
    "gdpr": "Datenschutzerklärung",
}

# ─── Sub-user (household) management — ADR-0006 ────────────────────────────
# Master authorization flag. WRITTEN by ga_manager / ga-fleet-manager (they
# hold `config:rw`); this component only READS it. Lives in /config (durable,
# survives Core updates), NOT /share (writable by any addon). Plain JSON file:
#   {"masters": [{"ha_user_id": "<uuid>"}, ...]}
# Relative to hass.config.path() → /config/ga/ga-master-users.json
MASTER_USERS_FILE = "ga/ga-master-users.json"

# One-time, master-issued sub-user invite PINs. 6-digit numeric to reuse the
# onboarding wizard's PIN step (ga-setup-pin, 000-000 format) verbatim. Stored
# HASHED (sha256) in the onboarding Store with a TTL; consumed on first join.
# Brute force is infeasible: one-time use + short TTL + exponential backoff.
INVITE_PIN_ALPHABET = "0123456789"
INVITE_PIN_LENGTH = 6
SUB_USER_INVITE_DEFAULT_TTL_H = 24
SUB_USER_INVITE_MAX_TTL_H = 168  # 7 days
SUB_USER_JOIN_MAX_DELAY = 3600  # backoff cap (s) on bad join attempts
SUB_USER_MIN_PASSWORD_LEN = 8

# Sub-user data-protection consent at join (ADR-0006 open point → best-effort).
# A sub-user is a SEPARATE data subject from the device owner, so the join must
# capture its own Datenschutz consent (the device-level GDPR consent the owner
# gave does not cover them). BEST-EFFORT / privacy-review-gated: we require the
# consent at join and record who/when/what-version alongside the sub-user's
# parent bookkeeping in the onboarding Store. The review may relocate the record
# or bump the policy version (→ re-consent) without touching this flow.
#
# The consent version is standalone (not folded into CONSENT_TYPES, which tracks
# DEVICE-level consents keyed by type in `state["consents"]`); sub-user consent
# is PER data subject and lives under `state["sub_users"][<uid>]["consent"]`.
SUB_USER_CONSENT_VERSION = 1
# The privacy policy the sub-user consents to. Placeholder page stood up in
# parallel; kept in sync with the frontend link + the device GDPR step.
DATENSCHUTZ_URL = "https://greenautarky.com/datenschutz"

# ─── Resident self-service reset (KB #169) ─────────────────────────────────
# Two master-only actions on the household "Verwalten" tab:
#
#   1. household reset — remove every sub-user. Pure Core-side, no restart.
#   2. site reset      — the full tenant-wipe. Core cannot stop Core, so the
#                        work happens in the ga_manager addon; this component
#                        only files a REQUEST.
#
# The seam for (2) is a marker file, deliberately NOT an HTTP call with the
# addon's bearer token: that token has no scopes today, so handing it to Core
# would turn a /config read into full device control (OTA, docker exec). A
# marker grants exactly one capability — "ask for a wipe" — and leaves
# ga_manager as the enforcement point (it re-validates and owns the manifest).
#
# Same directory as MASTER_USERS_FILE, i.e. /config/ga/ — durable, and mapped
# into the addon (which sees it as /homeassistant/ga/ on current Supervisor).
RESET_REQUEST_FILE = "ga/reset-request.json"
RESET_STATUS_FILE = "ga/reset-status.json"

# The resident's Ethernet choice after onboarding (Settings, Odoo #2226).
# Core cannot reach the host, so it files a request that a host service answers
# (see ethernet_settings.py). Relative to hass.config.path().
ETHERNET_REQUEST_FILE = "ga/ga-ethernet-request.json"
ETHERNET_RESULT_FILE = "ga/ga-ethernet-result.json"
# Bump when the marker payload changes shape; ga_manager refuses anything it
# does not know, so an old addon can never misread a new request.
RESET_REQUEST_SCHEMA_VERSION = 1
# A request older than this is stale — the addon drops it instead of wiping a
# device whose owner clicked five minutes ago and walked away. Also bounds the
# replay window if a marker somehow survives (see the /config/ga wipe gap).
RESET_REQUEST_TTL_S = 300
# Typed by the user before either reset arms. German on purpose: it is the
# resident's UI language, and a phrase you must type cannot be mistranslated
# into a click.
RESET_CONFIRM_PHRASE = "LÖSCHEN"
# Backoff scope for the device-PIN re-check that arms the site reset. Separate
# from the onboarding counters so a fumbled reset PIN can never lock a tenant
# out of their own onboarding, or vice versa.
RESET_PIN_SCOPE = "site_reset"

# Language the site presents to residents. Everything user-facing (wizard,
# strategy views, master card) is German today, and nothing in the GA flow
# sets `hass.config.language` — so HA's built-in "en" is not a statement of
# intent, it is just an unset field. Used to pick the default ROOM NAMES after
# a reset, where "like at installation" means Wohnzimmer, not Living Room.
SITE_DEFAULT_LANGUAGE = "de"
