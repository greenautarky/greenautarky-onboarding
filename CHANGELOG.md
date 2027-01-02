## 2.18.5

**One minimum password length for every account password this integration sets.** Home Assistant's own change-password dialog is not part of this integration and is unchanged.

- **Before:** the wizard page asked for 8 characters, but the server only checked that the wizard account's password and a reset password were not empty. Household members already had the 8-character minimum on the server.
- **After:** `create_user` (first account and "replace account") and `password_reset` answer 400 below `SUB_USER_MIN_PASSWORD_LEN` (8), with a message in German (default) or English. Existing passwords are not re-judged: signing in and the account step's "same address, same password" path work as before, whatever the length.

## 2.18.4

The PIN-only password reset works again (owner decision 2026-12-16 for BOSv1.6.2, confirmed for BOSv1.6.3 on 2026-12-31). Forward port of 2.17.3: 2.18.0 to 2.18.3 still had the reset switched off, so a device updated from BOSv1.6.2 would have lost it.

- **Before:** since 2.12.13 `/greenautarky-password-reset` and its two endpoints answered 403 `password_reset_disabled` for every PIN, so a resident who forgot the password had no way back in. **After:** the correct sticker PIN lists the resettable household users and sets a new password; a wrong PIN is a 401 that counts toward the backoff. Admin accounts are still never listed or reset; the user's sessions still end (ADR-0040 D6). Lock-out/backoff and the PIN-not-in-URL rule are unchanged. `PIN_ONLY_RESET_ENABLED` stays as a kill switch (False = 403 on both endpoints).
- **Accepted risk:** finding F3a of Odoo #1895 (the permanent label PIN alone can take over a household account, and the endpoint is reachable from the internet) is ACCEPTED RISK again until Odoo #1915 (press-to-confirm on the device key, V1.7) replaces this reset. The two safeguards below are the compensating controls.
- **Audit line for every attempt, success and refusal:** `GA-AUDIT password_reset action=<users|reset> outcome=<ok|refused_wrong_pin|refused_locked|refused_no_pin|refused_unknown_user|refused_bad_request> user_id=<HA user id|-> source=<client address|-> time=<UTC>` at WARNING in the Home Assistant Core log (logger `greenautarky_site.onboarding.password_reset`). No PIN, no password, and not the typed username (attacker-controlled text). NOT yet visible in the fleet-manager: the Core log is not shipped to Loki (the HA input of fluent-bit is parked), see the OS pull request.
- **Persistent notification for the residents after every successful reset:** "Your password was reset on <local time>. If this was not you, contact support." One notification per reset (a second reset does not overwrite the first). Home Assistant keeps persistent notifications in memory: a restart clears them.
- Tests (red against 2.17.2, green here): `test_password_reset_audit.py` (new: audit line per outcome, no secrets, notification per success, none on refusal), `test_password_reset_views.py` (now runs against the shipped default; the autouse fixture that switched the reset on is gone, `test_the_reset_ships_enabled`), `test_login_flow_2_12_13.py` (the "reset is disabled" test is now "reset is enabled over HTTP" plus a kill-switch test), `tests/device/test_password_reset_device.py` (forgot password -> reset with PIN -> logs in with the new password, plus the notification and the audit counter-check; canaries only).

## 2.18.3

**Room members that are not in the device registry yet are held and placed when they appear (Odoo #2325).** Before: `rooms/sync` placed only IEEEs already in the registry; the rest came back in `members_unknown` and were forgotten while the job read "succeeded". After a gateway replacement or reflash with a Zigbee restore, or a sensor placed in the app before its interview, the room stayed empty for good: no heating plan, no `radiator_data`.

- **Held, persisted.** An unplaced member with a full IEEE is kept in the component's own store (`rooms_pending_members`: IEEE -> room, since). It survives a Core restart.
- **Placed on arrival.** A device registry `create`/`update` event places a pending device in its room, and only if the device has no area yet. A device that already has an area (a resident moved it, or HA suggested one) is never moved; its pending entry is dropped. A room the resident deleted in the meantime is not recreated: the member is not placed (WARNING). A catch-up pass runs at setup and every 6 hours, for devices that joined while nobody listened. A late-placed device is named ("Thermostat 1") once its entities exist.
- **Counted.** The sync answer gains `placed`, `pending` (this request's members held for their device), `dropped` (cannot be held: not a full IEEE, or the list of 256 is full; never placed), `pending_total` and `expired`; each room gains `members_pending` and `members_dropped`. `members_unknown` keeps its meaning (everything not placed now = pending + dropped), so a caller that reads only it behaves as before. Status stays 200: nothing failed, the rest is on its way.
- **Not held forever.** An entry expires after 30 days (WARNING in the log, `expired` in the next answer). A redelivery of the same member does not renew it. New read-only `GET /api/greenautarky_site/rooms/pending` lists what is waiting: IEEE, plain `area_id`, since, expires_at.
- Limit: pending entries are placed by IEEE only; a Zigbee device that re-pairs under another IEEE is a different device. A device already placed by a later sync is left alone, as before (a sync is the installer's word at installation).

## 2.18.2

The resident's account step and the setup page no longer have dead ends (Odoo #2287). Seen on a device: account created, then an endless spinner, a consent page without text, a restart from the welcome page, and a 401 on the same address.


- **The first rooms sync no longer deletes a resident's own empty rooms (Odoo #1040).** The sweep that clears the Living Room / Kitchen / Bedroom Home Assistant's onboarding seeds deleted EVERY empty area the payload did not claim, so a room created before the first GA sync was lost. It now deletes only areas recognised as untouched onboarding defaults while empty: default name (configured language, English or German), the id HA derives from that name, not edited, the default icon or none, and a sibling created in the same loop. Time anchor: while no resident exists (no consent recorded and the wizard not completed - the normal case, the installer's rooms arrive first) there is no time limit and the defaults go as before; once a consent is recorded only areas created BEFORE the earliest one count (the resident cannot create a room before their wizard; a reset gives the next resident a new anchor). An unknown state (unreadable or inconsistent store, "completed" without a consent) or unreadable HA defaults: nothing is deleted. Any failure inside the sweep is logged and skipped; the sync still answers 200 and saves its ref map. GA's own German seed is still swept. Limit: a batch of default-named rooms an installer made before the hand-over looks the same and is swept. Rooms GA created earlier are not recorded before the first sync, so there is nothing reliable to sweep; a later sync still never sweeps.
- **Same address, another password** used to be a plain 401 on every try; the replace offer (409 `account_exists`) existed only for a different address. Now it is offered for the same address too, under the same guard (PIN proved by this browser in this run, onboarding not completed, the account is the one THIS run created). Completed onboarding, no PIN proof, or an account this run did not create: still refused. Not a way to take over a resident's account.
- **No lock-out of the run's own account.** "Too many attempts" after five tries is gone for the PIN-verified resident typing the address of the account this run created. Everyone else keeps 5 tries / 10 min. Replacing is limited to 10 / 10 min.
- **Resident-language messages.** The 401, the 400s, the 409 and "too many attempts" are German (English when the page language is English); the limit says how long to wait; a PIN session that ended answers with a German message and a code.
- **New `ga-setup-guard.js`**, a plain script loaded by the setup page before the compiled wizard (no change to the compiled bytes): after a reload the wizard resumes at the first step still to do, from the server's state (PIN proved: skip welcome and PIN; account exists: land on the account step with a hint); a spinner longer than 30 s becomes a German message with "Erneut versuchen"; a consent page that rendered no text is made inert with a reload button; a refused step because the PIN session ended returns to the PIN step; storage that throws (private mode, full or blocked) no longer blanks the whole wizard (reproduced: the wizard writes its language to localStorage in its first lifecycle step and one exception left no text and no buttons).
- **Consent text guard - what it is and is not.** The protection for BOTH consent pages (privacy and telemetry) is the guard making the page inert when it rendered no text. On top, the privacy POST carries `X-GA-Text-Shown` (characters on the page) and the server refuses one below 200 (409 `consent_text_not_shown`, nothing recorded). That header is a claim of the page: protection against a blank page in a normal browser, not proof of consent, since any client can send any number. The compiled wizard stores the telemetry decision over the websocket, not by POST, so no server check runs there (the `/telemetry` POST check serves other clients only). A page without the header (cached from before this version, running onboardings) is accepted and logged. A versioned text hash is a later step (follow-up in Odoo #2287).
- **One lock for `complete`, `create_user` and the replacement.** A `complete` that landed while a replacement was awaiting its deletes could hand out a new account and an auth_code after completion, and a double tap on "replace" raced into a KeyError (500). The three now run one at a time, and completion is checked again after the delete.
- **Language of the 403** (PIN session ended) follows the page language (`X-GA-Lang` from the guard), then Accept-Language.
- **A hung step cannot hold the lock.** `complete` and `create_user` are abandoned after 60 s with a German 503 (`step_timeout`); a `complete` whose save failed or was abandoned no longer leaves the device "completed" in memory only.

## 2.18.1

- **The fleet-manager "Admin" button now gets an admin past a pending onboarding.**
  Before: `/api/ga_remote_login` planted the tokens and a localStorage marker, then went to the
  destination (e.g. `/config`). While the onboarding is pending, the server-side wizard redirect answers
  every frontend path with a 302 to the setup wizard unless the request carries the `ga_bypass=1` cookie,
  and it cannot see the localStorage marker. Only `/admin` set the cookie. Result: the admin landed in the
  wizard. After: a successful ADMIN login sets the same cookie with the same attributes as `/admin`
  (one shared helper, `bypass_cookie.py`); a "resident" login deletes it, so the test-user view stays what the
  resident sees. A refused or failed login (bad signature, expired, replayed, malformed, refused resident)
  never touches the cookie. The cookie still grants nothing by itself: it only lifts the redirect for the
  frontend shell, API and websocket calls still need a Home Assistant token. Lifetime: the console-login cookie lasts 12 h, the same as the browser's operator marker (a test pins the two together), so a reload after an hour does not fall back into the wizard; `/admin` stays at 1 h. Known behaviour: a direct login at `/auth/authorize` without `/admin` still ends in the wizard while onboarding is pending; `/admin` is the documented way in. Same change as 2.17.1 on the BOSv1.6.2 line.

## 2.18.0

- **The resident can switch the Ethernet connection on and withdraw the consent again, in Settings (Odoo #2226).** Before: the wizard's Ethernet step was the only place the choice could be made, and it could only be recorded once; there was no way back. After: `GET/POST /api/greenautarky_site/ethernet_settings` (master or admin) serve the wizard's notice, same words, same version (a test compares them with the strings in the committed wizard bundle and pins the text to its version by hash), and record every change like the wizard does: `consents.ethernet` with `value`, `version`, `accepted_at`.
- **Withdrawing is refused when it would leave the device without a connection.** No mobile connection set up for the installation, no other connection that works right now (measured on the device, not read from a cache), an operator-fixed setting, or an alternative that does not survive the switch (Ethernet is then switched back on): 409 with the reason, nothing recorded. A device that does not answer changes nothing (503). The rule is enforced on the device and by this route; the card's switch is only the display of it. Open and not decided here: where Ethernet is the only connection, whether the legal basis is contract necessity rather than consent.
- Tests: `test_ethernet_settings_route.py` (the route against the real answers of the device script, kept as `tests/fixtures/ethernet_host_answers.json`), `test_ethernet_host_bridge.py`, `test_ethernet_notice_matches_wizard.py`, `tests/device/test_ethernet_settings_device.py`; red before, green after.

## 2.17.0

The setup wizard no longer has an Ethernet step (Odoo #2262, BOSv1.6.2-rc2 gate finding F6). Owner decision 2026-12-04/08: Ethernet is OFF after provisioning and only the fleet-manager switches it on, per device (ga_manager option `ethernet.force_enabled`). The resident switch in Einstellungen is a separate 1.6.3 item (#2226).

- **Before:** after the telemetry page a fresh device showed "Netzwerk-Einstellungen" with the Ethernet toggle ON by default; "Weiter" posted `/ethernet`, which ran `ga-manage-ethernet` - a binary that does not exist in the Core container - and answered HTTP 500. **After:** the telemetry page is the last page; its button finishes the setup (`/complete`). No Ethernet page, no Ethernet default, no request to `/ethernet`.
- **`POST /api/greenautarky_site/ethernet`** stays (PIN and not-completed gates unchanged) so an already-open page from an older bundle gets a clean answer: 200 `{status: ok, ethernet: managed_by_fleet_manager}`; it records nothing and never shells out. It cannot answer 500 any more.
- **No Ethernet consent is required** to complete (it never was; `REQUIRED_FOR_COMPLETE` is `gdpr` only). `ethernet` is no longer a versioned consent type: otherwise every device finishing the wizard would raise the persistent repair "Ethernet-Nutzung: Zustimmung erforderlich" at its next restart. A repair issue an earlier version already raised is deleted on the next consent check.
- **Stored data is migration-safe:** an existing `consents.ethernet` (with or without `value`) and `"ethernet"` in `steps_done` are left as they are and ignored; nothing reads or rewrites them.
- Bundle: the committed setup entry is patched in place (frontend source archived; see BUILD-INFO): step list, analytics -> finish, Ethernet render case removed. The two entry files are renamed to a new content hash (and `greenautarky-setup.html` follows) so a browser cache of the old entry cannot shadow them.
- Tests (red before, green after): `tests/test_ethernet_is_not_a_wizard_step.py` (endpoint with the real Core-container `FileNotFoundError`, no repair issue, legacy records), `tests/browser/test_wizard_has_no_ethernet_step_browser.py` (real browser on the committed bundle: last step finishes, no Ethernet page, no `/ethernet` request). `test_ethernet_consent_records_the_choice.py` is removed with the choice it tested. `test_setup_complete_refusal_browser.py` now drives the telemetry page as the last step.

## 2.16.0

- **An onboarding reset forgets the telemetry decision instead of recording one.** Before: the reset put the telemetry tiers back to their starting values through `async_set_preferences`, which records a decision (`accepted_at`, policy version), so a choice nobody made was on record. After: the reset calls `async_clear_preferences` and the stored record is removed; with no record the device sends neither tier, as after a fresh install, and the wizard's telemetry page starts from its defaults. The reset answer reads `telemetry_reset: "cleared"` (was `"reset"`). Needs greenautarky-telemetry 0.2.5; with an older one the reset answers 500 `telemetry_component_outdated` and changes nothing.
- Tests: `test_reset_forgets_the_telemetry_decision.py` (red before, green after); the console-login token checks of #94 ship here too.
- Also first released here: 2.15.0 below (never tagged on its own).

## 2.15.0

- **`GET /api/greenautarky_site/zigbee_devices`** carries the GA sticker label of each device (`label`, joined by IEEE) and `labels.status` (`ok` / `missing` / `unreadable`), read fresh from ga_manager's `/share/ga_manager/zigbee-labels.json` (Odoo #1905, contract v1). HA names are unchanged; nothing else shows the label.

## 2.13.0

Two read-only endpoints for the resident's Einstellungen page (Odoo #2144, #2145). No existing behaviour changes.

- **`GET /api/greenautarky_site/zigbee_devices`** — every Zigbee device with its room (HA area), battery % (only where the device has a battery entity) and LQI (its `*_linkquality` sensor), sorted by room. A device without an area comes back with `area: null` (the card says "ohne Raum"); it is never dropped. The zigbee2mqtt bridge is left out. A room-scoped sub-user gets only the devices of the rooms granted to them. A radio address is never returned as a name.
- **`GET /api/greenautarky_site/versions`** — what the device runs, read where it is observed, read fresh on every request: the GA release (`BOSv1.6.1-rc2`), OS, Supervisor, Core, plugins and every installed add-on from ga_manager's `/share/ga_manager/status.json` (needs ga_manager 0.277.6 for `ga_release`; older ga_manager: `bundle` is `null`, never a guess), and every custom integration from Core's own loader. A missing or corrupt report is returned as `status: missing|unreadable`.

## 2.12.13

Login-flow hardening (internal review 2026-11-11). The sticker PIN stays permanent by design (it is printed on the device label), so its protection comes from the session binding (F2), no PIN-only reset (F3a) and the lockout/rate limits - not from rotation.

- **F2: the PIN proof belongs to the browser that gave it.**
  Before: one correct PIN set a device-wide flag, and every client could then drive the account, consent, telemetry, Ethernet and finish steps. After: `verify_pin` hands that browser a random session in an httponly cookie (30 min idle timeout, renewed by each gated request, 2 h hard cap; kept server-side only as a hash, in memory; the persisted `pin_verified` flag is gone); every wizard POST needs it, a restart or a wizard reset ends all sessions, and `verify_pin` is no longer idempotent for other clients. `status.pin_verified` reports the caller's own session. Account adopt and replace are throttled per device (adopt 5 / 10 min, replace 3 / 10 min, then 429). `/admin` bypass unchanged.
- **F3a: PIN-only password reset is switched off over HTTP.**
  Before: the PIN alone reset any tenant password. After: `password_reset` and `password_reset/users` answer 403 `password_reset_disabled` ("contact support"); the reset page shows that text. Interim until the support-code reset lands (`PIN_ONLY_RESET_ENABLED`).
- **F3c: the PIN no longer travels in the URL.**
  Before: a label QR (`?pin=`) was forwarded through redirects and auto-filled and submitted by the wizard. After: redirects drop `pin` (`device` is kept), the wizard does not read it outside the sub-user invite link, and a printed QR simply opens the wizard. The committed setup bundle is patched in place (frontend source archived; noted in BUILD-INFO).
- **F4: `GET /api/greenautarky_site/status` is an allow-list.**
  Before: the whole persisted state, including sub-user invite hashes, user ids and lockout timers. After: `completed`, `tenant_mode`, `gdpr_accepted`, `steps_done`, `pin_required`, `pin_provisioned`, `pin_verified` only. Sub-user invite PINs are stored salted with scrypt (never the plain sha256); existing invites are migrated on load and keep working.

## 2.12.12

- **`/admin` now really gets an admin past a pending onboarding.**
  Before: `GET /admin` set the `ga_bypass=1` cookie and the status endpoint honoured it, but
  the server-side `IndexView.get` patch redirected every frontend route to the wizard while
  `completed=false` without looking at the cookie. Result: `/admin` -> HA login OK -> OAuth
  return `/config?code=...` -> 302 to the wizard; an admin could not get in while onboarding
  was pending. After: with the `ga_bypass=1` cookie the patch hands over to Home Assistant's
  own handler. Without the cookie nothing changes (pending -> wizard, completed -> HA). The
  cookie stays httponly, 1 h, and grants nothing on its own: IndexView serves only the
  frontend shell, API and websocket calls still need a HA token. Docstring of `/admin`
  corrected. No wizard bundle change.

## 2.12.11

(Unreleased when amended: review rounds 2 and 3 stay inside this version, no tag or release exists.)

- **The setup page no longer hides a refused "finish": the resident is told, and led back to
  the privacy step.**
  Before: since 2.12.10 `POST /complete` can answer 409 `consent_missing`. The page swallowed
  every error and sent the resident to the start page anyway - no message, the setup silently
  unfinished, and the next visit started the wizard again. After: on the last step a refused
  finish shows a FIXED German/English text (never the server's English message): "Die
  Einrichtung konnte nicht abgeschlossen werden, weil die Zustimmung zur Datenschutzerklärung
  fehlt. Bitte stimme ihr erneut zu." and shows the privacy step again. It is keyed on
  `code == "consent_missing"` with `gdpr` in `missing`; any other code falls back to the generic
  error. Accepting the privacy step finishes the setup straight away - it does NOT go back to
  the account step, so no second account is created. Browser Back from the re-shown privacy
  step clears the notice and the recovery state. Any other failure (409 without that code,
  5xx, network) shows "Die Einrichtung konnte nicht abgeschlossen werden. Bitte versuche es
  erneut." with a link "Zur Startseite" and stays on the last step. A 403 "already completed"
  (the finish landed earlier) counts as success and leaves like a 200. Only a successful
  finish leaves for the start page. The wizard bundle is rebuilt from the frontend branch
  `ga/wizard-complete-409-1695` (`frontend.lock.yaml` pins the full commit SHA, tagged
  `ga/onboarding-2.12.11` in greenautarky/frontend).
- **The "already completed" 403 carries a code.**
  Before: `{"message": "Onboarding already completed"}`. After: `{"code": "already_completed",
  "message": "..."}` so the page can tell it from the PIN gate's 403. Additive.
- **The account step refuses a second address in the same run.**
  Before: after a reload during the consent recovery (`completed` false, `account` in
  `steps_done`, `pin_verified` kept) a DIFFERENT address created a second Home Assistant user
  and a second Person; the console login "as resident" then refused on two marked accounts.
  The SAME address was already safe (adopted with its password, one user, one Person). After:
  409 `{"code": "account_exists", "hint": "r***@example.invalid", "message": ...}` and nothing is
  created; the page shows a fixed German/English text with the masked hint. The refusal is per
  run: a reset clears `steps_done`, so the next resident creates their own account; if the
  run's account was deleted, creating one is allowed again.
- **Review round 3: a resident who verified the PIN in this run can replace the not-yet-completed
  account.** (Decided 2026-11-09, option a.)
  Before: the 409 `account_exists` refusal of a second address was a dead end if the resident
  had mistyped the first address. After: the 409 body also carries `replaceable`. The request
  `create_user` with `"replace_account": true` deletes the previous HA user (with its login
  credential, Person, personal dashboard and main-user flag) and creates the new account, only
  if ALL of this holds: the run is PIN-verified and the device has a PIN file (a device without
  one is refused by the PIN gate with 403 `pin_not_provisioned`, replacement included - so on a
  no-PIN device nobody can replace anything); onboarding is not completed; the user id is the one
  THIS run's account step created itself (tracked in the wizard state; an adopted account is not
  replaceable) and is also in the account marker list; the user is not an owner, admin or system
  user. Otherwise the 409 stays (`replaceable: false`). The same address is still adopted. The
  page shows the offer "Konto ersetzen" with a German/English warning that the previous entry is
  discarded, only when the server says `replaceable: true`. `account` leaves `steps_done` while
  the swap runs, so a failure creating the new account cannot let `complete` pass with nobody
  able to log in. A reset forgets the tracked id. Frontend: `ga/wizard-complete-409-1695`,
  tagged `ga/onboarding-2.12.11-r3`.
- **Review round 3: the reset's telemetry stamp.** The reset writes the defaults through the
  telemetry component's `async_set_preferences`, which records a decision with a fresh
  `accepted_at` / `policy_version` (a never-onboarded device has `policy_version_accepted:
  null`). Checked: the wizard does not skip or pre-answer the telemetry step because of it (the
  step order is fixed, the toggles start from the defaults, the stale-consent banner reads only
  `consent_is_stale`, and the stamp is current so it is false). Restoring the never-decided
  record needs a new entry point in greenautarky_telemetry; not part of this change.
- **An onboarding reset now starts a new resident: new consent, new telemetry choice, new PIN
  proof.**
  Before: `POST /reset` (QA, flasher, support) kept `consents` (the previous resident's privacy
  consent still opened the finish gate), kept the `greenautarky_telemetry` preferences (their
  Tier 2 opt-in kept the consent-based processing running) and kept `pin_verified` (the next
  person never proved physical access). After: `consents` is cleared, the telemetry
  preferences go back to the defaults the wizard starts from (Tier 1 on, Tier 2 off) through
  the telemetry component's own `async_set_preferences`, and `pin_verified` is false, so the
  PIN step runs again (the PIN file and the attempt/lock counters are untouched). The response
  gains `telemetry_reset`: `reset` or `absent` (no telemetry component). What holds: a
  telemetry failure changes nothing; a failure saving the wizard state after a successful
  telemetry reset leaves telemetry reset and returns 500 (`state_save_failed`); retry is
  idempotent. A telemetry component older than 0.2.4 (review round 3) is a loud HTTP 500
  `telemetry_component_outdated` - telemetry could not be reset, the component must be
  updated - and changes nothing; it used to answer ok with `legacy` while the previous
  Tier 2 opt-in stayed active. Anything that relies on a consent, a telemetry
  choice or the PIN proof surviving a reset has to redo it. Decided 2026-11-09.
  Tests: backend red before / green after (consents, telemetry tiers, `pin_verified` with the
  real PIN gate, second address, 403 code); browser red before / green after (403, 500,
  network error, generic notice with a way out, Back after recovery); the happy path to the
  start page, a PIN-gate 403 that does not count as success, "consent after a reset can
  complete", "a non-admin reset is refused", the first account of a run and a new run after a
  reset are must-pass. Odoo #1695.

## 2.12.10

- **`complete` refuses to close the setup wizard without a recorded GDPR consent.**
  Until 2.12.9 `POST /complete` answered 200 and persisted `completed: true` while
  `consents` was empty and `/consent/status` listed `gdpr` as outdated. It now answers 409
  (`code: consent_missing`, `missing: ["gdpr"]`, with a message) until the versioned
  `consents.gdpr` record is current. The wizard's own GDPR step now writes that record
  (it only set the legacy `gdpr_accepted` flag before), and a "no" to the GDPR step answers
  400 instead of marking the step done. Ethernet stays a choice, not a precondition.
  Tests: 7 red before, green after; a full-consent case and an Ethernet-skipped case are
  must-pass. Odoo #1004.

## 2.12.9

- **A resident is never offered the Zigbee coordinator's "Permit join" switch.**
  zigbee2mqtt publishes the bridge's `permit_join` as a primary switch, and the home model
  reads a device's role from what it exposes, so the coordinator counted as a plug. A
  house-wide user then found "Zigbee2MQTT Bridge Permit join" on the flat overview that is
  shown while no device is placed in a room — right after the setup wizard — and could open
  the Zigbee network for pairing. The bridge (identified by zigbee2mqtt's own
  `zigbee2mqtt_bridge_<ieee>` device identifier, not by its name) now has the role
  `infrastructure`, which offers no controls, roomless or in a room. Its entities stay in
  Home Assistant unchanged, so an installer still pairs devices with it.
  Tests: 2 red before, green after; plug and thermostat must-pass; removing the rule turns
  them red again. Odoo #1479.

## 2.12.8

- **The setup wizard refuses a device without a PIN file instead of opening every step.**
  Until 2.12.7 a missing sticker-PIN file meant "no verification needed", so the account,
  GDPR, telemetry, ethernet and complete steps ran without any proof of physical access.
  The gate now fails closed: without the file every gated step answers 403
  (`code: pin_not_provisioned`, "This device has not been set up yet. Please contact your
  installer."). The status endpoint always reports `pin_required: true` (plus the new
  `pin_provisioned`), so the wizard shows the PIN page instead of skipping it and failing one
  step later. Every provisioned device carries the PIN, and a tenant wipe keeps it.
  Tests: 6 red before, green after; tests whose subject is not the PIN now opt out of the gate explicitly
  (`pin_not_under_test`) instead of relying on the missing file. Odoo #1440.

## 2.12.7

- **An admin login from the fleet-manager is never trapped by the open onboarding wizard.**
  `/api/ga_remote_login` (admin) writes a browser marker `ga_operator_session` before its
  redirect; `ga-onboarding-redirect.js` skips the wizard redirect while the marker is younger
  than 12 h. The test-user (`as: resident`) login clears it, so that view stays what the
  resident sees. Found on the staging canary after a clean flash (2026-10-30): "Admin" landed on
  the setup page. Tests: 3 unit + 4 browser (red before, green after).

## 2.12.6

- **The console login can sign in as the resident.** The signed login token may now
  carry `as: "resident"`; the session is then minted for the account the GA
  onboarding itself created, so an operator sees what the resident sees.
  The account is identified by a new record written by the account step
  (`onboarding_account_user_ids` in the onboarding state; an adopted account is
  recorded once, a retry adds nothing). Exactly one recorded account that still
  exists, is active and is not a system user is signed in; none or several is
  refused with a message (HTTP 409), never a guess and never a fall back to the
  admin. An unknown `as` value is refused (HTTP 400). `as` is read from the
  HMAC-covered payload only. A token without `as` behaves exactly as before.
  A device onboarded before this release has no record and refuses until its
  onboarding is run again. Tests: `tests/test_console_login_as_resident.py`
  (16) and one in `tests/test_onboarding_account_step.py`; red against code that
  ignores `as` (12 fail) and against code that picks one of several (2 fail),
  green now, full suite green.

## 2.12.5

- **The console login can land on a destination other than `/`.** After it plants a
  session the page used to always go to `/`, which on a device with unfinished
  onboarding is the wizard. The signed login token may now carry an optional
  `dest`; it is read from the HMAC-covered payload only (never the query string)
  and validated to a single-slash same-origin absolute path (`//host`, `/\host`,
  schemes, relative paths, empty and control characters fall back to `/`). A token
  without `dest` behaves exactly as before. Tests: `tests/test_console_login_dest.py`
  (31, import-free validator in `console_dest.py`), red on the previous code,
  green now.

## 2.12.4

- **A room the resident renamed in Home Assistant is no longer duplicated by the
  next rooms-sync (Odoo #1336).** Rooms installed by name only (every flat
  installed before ga_manager 0.254.0, whose route dropped the room `ref`) were
  matched by their CURRENT name. After a rename ("Badezimmer" -> "WC") the next
  sync found neither the ref nor the name, created `badezimmer_2`, moved the
  sensors into it and left the heating plan on the empty original. The sync now
  falls back, after ref and current name, to the record this handler wrote
  itself — `rooms_sync_installed_names` (area_id -> installed name) — adopts the
  renamed area (`matched_on: "installed_name"`, `renamed_by_resident: true`),
  keeps the resident's name and records the ref as an alias, so every later
  sync matches on `ref_alias`. Two existing areas installed under one name (a
  flat already split by the bug) are refused as ambiguous instead of growing a
  third. After a factory reset (registry and store wiped) rooms come back under
  their refs with the installer's names, by design. Tests: 5 new in
  `tests/test_rooms_sync.py`, 3 red before the fix (rename duplicates, ref
  transition duplicates, ambiguity creates a third area); full suite green
  (336 passed). Proven end to end on the staging canary through the fleet-manager
  and ga_manager 0.254.0: rename, sync, re-sync — no duplicate area, alias and
  kind label recorded.

## 2.12.3

- **The Ethernet step now records what the resident chose.** `consents.ethernet`
  was written as `{version, accepted_at}` whether the switch was on or off, so
  the record said "accepted" with no value (found on the BOSv1.5.1-rc4 bench
  run, 2026-10-13; EthernetView called `async_record_consent` unconditionally
  and `enable_ethernet` was never stored). The record now carries
  `value: true|false`. Backwards compatible: `value` is an additive key, the
  version check (`get_outdated_consents`) never reads it, and records written
  before 2.12.3 simply have no `value` (= unknown, not "off"). Other consent
  types are unchanged (no `value`). Tests: on is stored as true, off as false,
  an absent field as false, and legacy and new records are both current
  (`tests/test_ethernet_consent_records_the_choice.py`; red before the fix: 4
  of 5 failed). No frontend change; bundle unchanged.

## 2.12.2

- **The wizard no longer shows the "Ihr KI-Butler" info page.** Decision
  2026-10-13: the page ("Über Ihren GreenAutarky KI-Butler", "Erste Schritte",
  "Hilfe benötigt?") is removed. After the account is created the wizard goes
  straight to the telemetry step; the progress bar now spans 6 steps instead
  of 7. The page was frontend-only: the server never recorded a step for it, so
  nothing server-side changes and a device whose state still lists
  `info_pages` completes like any other (test added). Bundle rebuilt from
  greenautarky/frontend branch `ga/remove-ki-butler-info-step` (97006c336, on
  the previous pin 17848cbfc); build stamp 20261013.0. Measured against the
  2.12.1 bundle: the wizard strings go from 98 to 97 per language: exactly 1 DE
  + 1 EN are gone (`info_pages.header`) and no other string differs, in both
  entry bundles (es5, latest); the 2.12.1 welcome and Ethernet texts are
  unchanged. The unused `page-info` and
  `ga-setup-info-pages` components were deleted there.

## 2.12.1

- **Two wizard texts reworded, German and English, approved 2026-10-12.**
  Welcome intro: "Lassen Sie uns Ihr Smart Home einrichten." becomes "Lassen
  Sie uns Ihren KI-Butler einrichten." (EN: "Let us set up your KI-Butler.").
  Ethernet intro: now says the device connects over mobile (LTE) by default
  and that enabling Ethernet additionally makes it reachable on the local
  network (DE and EN). "KI-Butler" stays untranslated (product name). UI and
  behaviour are unchanged. Bundle rebuilt from greenautarky/frontend branch
  `ga/wizard-texts-2026-10-12` (17848cbfc, on the previous pin 8e780bc72);
  the unused GA_WELCOME_* constants were removed there. Measured: of the 98 DE
  + 98 EN wizard strings exactly 2 DE + 2 EN differ from the previous bundle,
  in both entry bundles (es5, latest). Worker chunk names also changed
  (minifier variable names only); build stamp 20261012.0.

## 2.12.0

- **A new resident sees a 24-hour clock and day-month-year dates.** Home
  Assistant keeps the time and date format per person, in their frontend user
  data (`.storage/frontend.user_data_<user_id>`, key `language`, fields
  `time_format` and `date_format`). A user who never opened Profile has none,
  and the frontend then uses the format of the BROWSER's language — a phone in
  English drew the temperature and humidity charts with 12-hour times
  (reported 2026-10-08). There is no site-wide default for these fields in
  Core 2026.8 (`frontend.system_data` carries `core`, `home` and `energy`
  only). Both places this component creates a person now write
  `time_format: "24"` and `date_format: "DMY"` through Core's own frontend
  user store: the wizard's account step and a household member joining by
  invite. A field is written only while it is unset or `"language"`
  (Profile's "auto"); `"12"`, `"system"`, `"MDY"`, `"YMD"` are never touched,
  so an account the account step adopts on a retry keeps what its owner
  chose. Existing users are backfilled by ga_manager 0.236.0 with the same
  rule. Tests: the real account-step and join views, read back from Core's
  store and from `.storage` (`tests/test_onboarding_account_step.py`,
  `tests/test_sub_user_join.py`), and the guard on its own
  (`tests/test_locale_defaults.py`; removing it turns 6 tests red).

## 2.11.0

- **The wizard's JavaScript is sent compressed.** Every served `.js`/`.html`
  in the wizard bundle went over the wire uncompressed although browsers
  accept gzip: Home Assistant's static routes (aiohttp `FileResponse`) never
  compress on the fly, they serve a precompressed `<file>.gz` sibling when one
  exists — and the bundle shipped none. Measured 2026-09-25 on a canary: the
  entry bundle `greenautarky-setup.<hash>.js` answered `Content-Length: 735608`
  with no `Content-Encoding`. The release artifact now carries a `.gz` for each
  of the 929 served assets; the entry bundle drops from 735,608 to 228,641
  bytes on the wire (−69 %), the HTML shell from 20,144 to 14,603. It matters
  most where onboarding happens: a resident on weak Wi-Fi first meets the
  device through this page.
  The `.gz` files are generated at packaging time, not committed:
  `scripts/package_release.sh` (called by `release.yml`) writes them with
  `gzip -9 -n` on the staged tree, checks that tree with
  `build_bundle.sh --check-compressed` and tars exactly it. Enforced by
  `tests/test_release_package.py` (unpacks the real tarball),
  `tests/test_precompressed_bundle.py` (HA's route answers
  `Content-Encoding: gzip` and decodes to the file) and `--check-compressed`
  in CI. Cost: the shipped component grows by about 6.6 MB of `.gz`.
  Only the wizard bundle gets `.gz` siblings; no file in it is modified at
  serve time. The login page that 2.10.0 injects its script into is Core's
  file and is sent from memory, not through `FileResponse` — pinned by a test
  that puts a stale `authorize.html.gz` next to it and requests with
  `Accept-Encoding: gzip` (red when the injected page is served as a file).

## 2.10.0

- **"Forgot password?" on the login page leads to our PIN reset.** Home
  Assistant's login page linked it to home-assistant.io — container command
  lines, written for whoever runs the server. A resident who forgot the
  password landed there, while the component has shipped a PIN reset
  (`/greenautarky-password-reset`: sticker PIN → pick the household user → new
  password; admin accounts excluded) that nothing linked to. `/auth/authorize`
  is now served with a small script that points the link there and opens it in
  the same tab; only on devices with an onboarding PIN, since the reset needs
  one. If Core ever serves the page differently, the stock link stays and the
  log says so at WARNING (ADR-0040).
- **The reset endpoints are tested.** They had no test at all: PIN required,
  a wrong PIN counts and arms the backoff, the master is listed and resettable
  (the new password logs in, the old one does not), an admin is neither. New
  `browser` tier + CI job runs the link script in Chromium against a local fake
  page; a device test resets a disposable sub-user on a canary and an e2e test
  follows the real login page's link.
- **A password reset ends that user's sessions.** After the new password is
  set, every refresh token of the reset user is revoked, so a browser or app
  still logged in with the old password is logged out. Other users' sessions,
  the admin's included, are untouched. Unit test against Home Assistant's auth
  manager; the device test checks that a session opened with the old password
  no longer refreshes (ADR-0040 D6).
- **The login page's "Help" button no longer leads to home-assistant.io.** The
  same injected script handles it: while `HELP_URL` in
  `forgot_password_link.py` is empty (the shipped value) the button is
  removed; once a GreenAutarky help page is live, setting the constant points
  the button there, in the same tab. Browser tier covers both values and the
  stock page; the e2e test asserts nothing on the real login page links to
  home-assistant.io (ADR-0040 D7).

- **A release now opens its own OS pin PR.** New workflow `pin-os.yml` runs
  after a successful Release (tag push) and opens a PR on
  ha-operating-system moving `greenautarky-site` in `version.yaml` to the new
  version (`scripts/ci/pin_os.sh`). The pin used to be a manual step that
  nothing reminded anyone of. Idempotent; fails loudly without the
  `DOWNSTREAM_SYNC_PAT` secret instead of staying green. CI only, no
  component change.

## 2.9.5

- **The account step survives a dropped request.** A create_user request cut
  off between the credential and the user link — a browser closed, a phone
  locked, a Wi-Fi hop — left a credential nobody owned, and every later attempt
  with that address answered 400. A resident whose first attempt was cut off
  could never finish onboarding with their own address. The step now finishes
  such an account after checking the password (a wrong one stays a 401), reuses
  the user the dropped attempt made (never the owner), and creates user,
  credential and link under `asyncio.shield` so a disconnect cannot split them.
  The existence check it relied on called a method Home Assistant's provider
  does not have and read the error as "exists"; it now reads the provider's
  user list (#64).

## 2.9.4

- **A sub-user invite is a link now.** `POST …/sub_user/invite` returns
  `invite_url` next to the PIN — `…/greenautarky-join?pin=…` — built from Home
  Assistant's external URL, which on a GA device is the resident URL. If HA
  knows no external URL the field is absent and the reason is logged at
  WARNING; a guessed address the recipient cannot reach is worse than six
  digits. The PIN stays in the answer, because a link is useless when it has to
  be read out over the phone.
- **Redirects keep what the caller sent.** This shipped once as the `/` → wizard
  redirect dropping the QR code's `?pin=&device=` (fixed in 2.7.1 — for that
  route). A sweep found the same shape twice more, untouched: `/greenautarky-join`
  and `/greenautarky-setup`. The join one is what stood between an invite LINK
  and six typed digits: the frontend has read `?pin=` from the URL since it was
  written. All three now go through one `redirect_keeping_query`, the route's own
  parameters win over the caller's, and a gate fails the build when a redirect is
  built without it — because a fix applied per site is a fix that comes back.
## 2.9.3

- **`complete` refuses while no resident account exists.** It is a one-way
  door: it sets `completed: true`, after which every other wizard step —
  `create_user` above all — is refused, so a flow that reaches it without an
  account leaves a device that counts as onboarded and has nobody who can log
  in. Measured 2026-09-22 on a bench device: `create_user` was rejected for a
  missing `client_id`, the flow carried on, `complete` accepted the PIN, and
  the device ended with one admin (created by converge) and no resident; the
  only ways back were an admin token or a reflash. The 2.9.1 PIN gate cannot
  catch this — the caller had the PIN. What was missing is ORDER.
  The guard reads the recorded `account` step, not a user count: every device
  carries the converge-created admin, so counting would pass on exactly the
  broken device.

## 2.9.2 — 2026-09-17

### fix(wizard): the telemetry step records a consent, not two flat booleans

The step wrote `error_logs` / `metrics` as flat keys into
`greenautarky_telemetry`'s preferences dict and saved that. The v2 record's
truth is `tiers.<tier>.value`, which the flat write never touched, and the OS
gate (`ga-telemetry-gate`) reads the tiers. Measured on a bench device on
2026-09-16: the resident said yes to Tier 2, the store said `tier2: false`
next to `metrics: true`. Tier 1 looked right only because its default is `True`.

The step now calls `greenautarky_telemetry.async_set_preferences` (0.2.4). On
a device with an older telemetry component it keeps the flat write and logs a
WARNING saying the tier record is partial — a silent fallback is the same
defect under another name. Tests: three, two red on 2.9.1.

## 2.9.1 — 2026-09-16

### fix(wizard): telemetry, ethernet and complete stand behind the PIN too

The wizard's PIN proves physical access, and the account and GDPR steps refused
to run without it. Three other steps did not ask: `telemetry`, `ethernet` and
`complete`. An unauthenticated, empty `POST /api/greenautarky_site/complete`
answered 200, set `completed: true` and removed the wizard — on a device that
had no resident account yet. From then on nobody could log in, and only an
admin token could reset it.

Found on a bench device on 2026-09-16 by a scripted onboarding that sent empty
payloads by mistake: every gated step answered 403, `complete` answered 200.

All three now call the same `_check_pin_verified` the account step does. A
device without a PIN file keeps working as before. Tests: three red on 2.9.0,
plus one proving the gate still opens and one for the no-PIN-file case.

## 2.9.0 — 2026-09-16

### feat(home-model): a room offers a chosen set of controls, not everything else

The room view offered residents a switch labelled "Smart temperature control" —
English, unexplained, one per thermostat, and not ours: a Sonoff TRV publishes
it, zigbee2mqtt forwards it, Home Assistant makes a switch, and the room listed
it because nothing said not to. It changes how the valve regulates.

Its two siblings on the same device are the argument: `child_lock` and
`open_window` carry `entity_category: config` and were filtered, while this one
carries `None`. Whether a resident saw a vendor knob depended on how the vendor
had labelled it — a race against firmware nobody here controls.

The device's ROLE now decides and each role names what it offers (ADR-0014
Amendment 1): climate → {climate}, light → {light}, switch → {switch}. The role
is read from what the device exposes, never from a model table.

The allow-list governs CONTROLS only: a valve's temperature reading is not a
control and keeps feeding the room's history charts. An entity with no device is
kept — firmware brings devices, a person brings helpers.
## 2.8.0 — 2026-09-16

### feat(rooms-sync): a device placed in a room gets a name a resident can read

Every paired device kept the name zigbee2mqtt gave it — its IEEE address — so
the resident's screen showed `0x0cae5ffff…` wherever a name belonged. The
24-hour humidity chart was worse than ugly: three series from ONE sensor, all
three labelled with the same address, so the legend carried no information.

Placement is the one moment where the name can be derived: the room is known
and the device's entities exist. The kind comes from what the device CAN DO — a
climate entity makes a Thermostat, temperature + humidity a Klimasensor — never
from a model table, which would be wrong the day different hardware is sourced
and wrong silently.

A name a human chose is never touched, a device with a real name from its
integration keeps it, an undeterminable kind stays unnamed rather than guessed,
and numbering is per room so two valves read "Thermostat 1" and "Thermostat 2".

## 2.7.5 — 2026-09-15

### fix(rooms-sync): a re-sync must not collide with the rooms it installed itself

Measured on a canary on 2026-09-15:
`rooms-sync: 3 of 3 room(s) FAILED: Office (ValueError), Schlafzimmer
(ValueError), Wohnzimmer (ValueError)` — on **every** re-sync. Two of four
thermostats therefore never reached a room, and the heating engine had no valve
to work with.

`claimed` is documented and read as "areas taken **during this run**" — the
name-collision guard raises on it, and `_sweep_unclaimed` refuses to delete on
it. It was seeded from `installed`, the ref map of **earlier** syncs. So on a
re-sync every room collided with the area it had installed itself, and said
`the area already holding this name belongs to another room in this sync`,
which was true of none of them.

It bit the flats installed by a pre-2.5.0 build and only those: back then
`_find_area` matched BY NAME, so the ref map was written under the areas'
name-derived ids and no ref alias was ever recorded (`_remember_ref` did not
exist). Ref-only matching cannot find those areas, the handler falls through to
the name lookup, and the guard sees an id that is in the ref map. Worse, the
guard was **self-perpetuating**: it raised before `_remember_ref` could write
the alias down, so the state that triggered it was never repaired and the next
sync failed identically.

* `claimed` now holds only what this run took. The sweep is unaffected by
  construction: it runs only when `first_sync`, i.e. only when the ref map is
  empty — exactly the case where the old seeding contributed nothing.
* The message no longer lies. A genuine collision (two rooms in ONE request
  asking for one name) now names the request and the ref of the room that took
  the name; the adoption path says out loud what it found — which area, that it
  carries no ref alias, and whether an earlier sync had installed it. Area ids
  stay in the log, because for a resident-made room the id is their room name.
* The first re-sync now **heals** the flat: it adopts by name, records the ref
  as an alias, and every sync after that matches on `ref_alias`.

Three new tests, all red against 2.7.4: the real field shape (areas under
name-derived ids with no alias + a pre-populated ref map + separate `ref`/`kind`),
the heal, and the honest message. The pre-2.5.0 `type` test that passed through
all of this is kept — it describes older GACI builds correctly, it was merely
insufficient.

## 2.7.4 — 2026-09-15

### fix(sidebar): the stock-panel sweep is an invariant, not a schedule

Measured on a canary on 2026-09-15, logged in as the resident account the
wizard creates: four of the six panels in `GA_HIDDEN_DEFAULT_PANELS` were gone
and `map` and `todo` were still in the sidebar — the two the sweep had been
*extended for*. Its docstring named `todo` as the reason the second run existed.

Neither startup ordering nor a Core rename explains it. **Both survivors are
registered by Home Assistant's own onboarding completion**, which on a GA device
happens while the resident walks through our wizard, long after the last sweep:
`POST /api/onboarding/core_config` creates a `shopping_list` config entry whose
`todo` platform registers the `todo` panel, and lovelace's onboarding listener
creates the `map` dashboard, whose collection listener registers the `map`
panel. The four that did disappear arrive via `default_config` at boot, which is
why the first run caught them and the defect looked like "two panels are
special".

So the defect class is a one-shot mutation of a registry other integrations keep
writing to; any fixed number of sweeps loses the same race at the next
registration. The component now subscribes to `frontend.EVENT_PANELS_UPDATED` —
the registry's own change signal — and re-establishes the invariant whenever the
registry changes. Edge-triggered on the exact mutation, not a timer polling for
one, and it terminates: a removal fires the event once more and the next pass
finds nothing.

The tests assert the panel registry's CONTENTS at each of the three moments a
panel can appear (before setup, between setup and started, after started), not
that a function was called — the previous design proved the call, and the call
was never the outcome.

### fix(config): `hide_default_panels` is read, after being documented for months

The sweep's comment had promised *"reversible without a redeploy: set
`greenautarky_site: hide_default_panels: false`"* since the day it was written.
Nothing read the key. `CONFIG_SCHEMA` was `cv.empty_config_schema(DOMAIN)`,
which does not raise — it logs *"the greenautarky_site integration does not
support any configuration parameters"* at ERROR and hands the config on. So an
operator who followed the comment got a config error saying the key does not
exist **and** a sweep that ran anyway.

The schema now accepts the documented key (and still accepts the bare
`greenautarky_site:` that ga_manager's converge writes), rejects a typo inside
the block instead of ignoring it, and the option gates the sweep.

### fix(dashboards): the personal board is not a sidebar entry

A resident's sidebar carried a panel named after their own username,
`ga-home-<slug>`. That is not a stock-HA leak: **we** register it, with a
sidebar title and an icon. It is now registered with `sidebar_title=None` /
`sidebar_icon=None`, which is HA's own mechanism — `ha-sidebar.ts`'s
`computePanels` skips any non-default panel with a falsy title, the oldest and
most portable of the three filters there.

The board itself is untouched: the panel stays registered, `/ga-home-<slug>`
still resolves, its config still loads, and the master console still manages it.
`ga-home` (the strategy HA's default Overview renders through) and
`ga-home-<slug>` (a per-user board) share a prefix and nothing else — a test
asserts the Übersicht survives, so a future prefix match cannot quietly take it.

### docs: `docs/RESIDENT-SIDEBAR.md`

The three mechanisms that decide what a resident's sidebar holds, which are
ours, and why the header search control is **not cleanly removable** from a
custom component — HA's only supported flag for it, `hass.kioskMode`, is
client-side only and also removes the sidebar and the menu button. Written down
with the cost of doing it anyway, so the question does not get re-opened from
memory.

## 2.7.3

### fix(wizard): the bundle asks for the paths the component actually serves

A freshly flashed device rendered a **blank page** for the setup wizard: the
vendored bundle requested a retired static mount and a retired API namespace,
every request 404'd, the panel element never upgraded, and onboarding was
impossible.

**The cause is structural, and that is the part worth remembering.** The
component's namespace had never existed in the producer repository — not on any
branch, not in any commit. The bundle that had been correct for months was
correct because its paths were rewritten *after* vendoring. So nothing was
stale: **every rebuild reproduced the defect**, and the day someone rebuilt, the
wizard died. Correcting the bytes again would have held until the next rebuild.

Fixed in the producer instead: every GA URL now derives from one domain
constant, so the two sides cannot drift.

### fix(bundle): stamp a real version before building

The wizard footer's build id and the frontend logger name carried the
`0.0.0.dev0` placeholder. The producer's version resolver reads its own project
metadata and accepts a CalVer; injecting one used to be the retired Core fork
CI's step and left with the fork, so every bundle produced since carried the
placeholder — while an e2e test on the device already asserts the rendered
version is *not* that placeholder. `--regen` now stamps a CalVer into the clone
**before** the build, validates the format, and refuses rather than guesses if
the placeholder it expects is absent. It is never patched into the built bytes:
hand-correcting a vendored artifact downstream is the habit that caused the
defect above.

### ci(bundle): the bundle and the component must agree on where things live

`--check` verified that the committed bytes were unchanged and the file set
intact. Both were true; neither answers whether the bytes are *right*. Two
sources claimed the same truth side by side in this repo and nothing compared
them. It now asserts that every static prefix matches `URL_BASE`, every
`greenautarky*` API namespace matches `DOMAIN`, every namespace token is the
component's own (the panel's i18n namespace is derived from the entry name;
sibling components are an explicit, commented list), and that no dev placeholder
is present. Constants are read from the live source, never restated. If a
constant cannot be read, or the scan inspects zero files or matches zero
references, the gate **fails** — it never skips.

`tests/gates/bundle_paths/selftest.sh` drives the real script over throwaway
fixtures in both directions — 13 cases, 8 must-fail and 5 must-pass — and runs
on every PR. must-pass is not padding: a gate that flags everything is
overridden by reflex, so the stock Home Assistant namespaces, the panel's own
i18n keys, a WebSocket call to a real sibling component and a
consistently-applied future rename are all pinned as cases that must *not* fire.

**A comparison gate catches two sources that disagree. It cannot catch two that
agree because someone keeps correcting one of them** — there, remove the second
source instead.

### fix(rooms-sync): one unmatchable room must not leave the whole flat unplaced

`POST /api/greenautarky_site/rooms/sync` answered **500** for the entire
request whenever a single room could not be created, and it did so *before*
reaching the device placement at the end of the loop — so one room took every
room's devices with it, and nothing downstream that reads an `area_id` (the
heating engine, for one) had anything to read.

**Cause.** Rooms/sync is not the only thing that creates areas; the
device-placement path creates them too, and it has no ref to work with, so its
areas carry `id = slug(name)`. `_find_area` matches **by ref only** — on
purpose, and that decision stands: the name fallback it replaced made a room's
identity depend on whatever text the installer happened to type. The ref
therefore does not match, the handler falls into its `created` branch, and Home
Assistant refuses a second area under a name already in use — by **raising**.
`async_create` and `async_update` both raise it, the raise escaped the per-room
loop, and the whole request died with it.

**Fix, in two halves.**

- **A room fails alone.** The per-room body is wrapped: a failure is counted,
  named and reported *for that room*, and the batch carries on and still places
  every device it can. The response gained `ok` / `failed` and a per-room
  `ok` / `error`, and answers **207** rather than 200 when anything failed — a
  batch that did not fully apply must not read as success. A batch with a
  failure in it also sweeps nothing, because a failed room claims no area and
  the sweep deletes unclaimed empty ones.
- **A name collision is resolved, not thrown.** An area whose name *is* the
  room's name is that room; it simply carries a slug id. Home Assistant fixes
  an `area_id` at creation and offers no way to change it (`async_update` has
  no `id` parameter), so the ref can never become the id — the mapping has to
  be written down instead. It is written to the area's **alias**, using HA's
  own indexed lookup: it lives in `core.area_registry` next to the id, survives
  restarts and a reset of this component's store, and carries no uniqueness
  constraint, so recording it cannot itself raise. `_find_area` gained that one
  extra lookup — still keyed on the **ref**, still never on the name.

The same recording repairs a sibling the code previously only warned about: a
ref that does not survive HA's slugify round-trip (`room__1a4` → id
`room_1a4`) produced a room its own ref could not address, and the next sync
built a duplicate beside it or raised on the name.

Nine tests, each demonstrated failing against the unfixed handler first. They
assert the **outcome** — that devices end up carrying an `area_id` — not the
status code, because a 200 with nothing placed is the exact failure being
fixed here; a mutation that adopts the room, answers 200 and skips the
placement turns five of them red. `_find_area`'s ref-only rule, the resident's
rename signal, the sweep's safety properties and the legacy `type` contract are
all unchanged and still covered.

## 2.7.2

### feat(wizard): dark-mode fix, a "Zurück" step, and real DE/EN localisation

Re-vendors the setup-wizard bundle from greenautarky/frontend with three
fixes from Ahmad's feedback (frontend PR `ga/wizard-feedback-fixes-512`):

- **Dark-mode readability.** The "Betriebsnotwendige Daten" (tier-0) consent
  card used a CSS variable defined nowhere, so its light fallback won in dark
  mode and the heading rendered light-on-light. It now uses
  `--secondary-background-color`, which is themed in both light and dark.
- **A "Zurück" (back) step.** The wizard was forward-only. It now keeps a
  step history and a `ga-setup-back` event, wires the browser Back button to
  the same transition, and adds a back button to gdpr / info_pages /
  analytics / ethernet — while structurally refusing to step back across the
  PIN gate or back into account creation (which would mint a second account).
  Returning to the analytics step restores the consent toggles.
- **Real DE/EN localisation.** Every step now renders through `localize()`
  from bundled German/English tables (the picker previously changed nothing
  visible); the picker is restricted to German/English with German the
  default. GDPR / DSGVO Art. 6 legal lines are **not** machine-translated —
  they still show the reviewed German text pending a lawyer's English sign-off.

Bundle provenance updated in `frontend.lock.yaml` + `frontend_bundle/BUILD-INFO.txt`;
`scripts/build_bundle.sh --check` re-verifies the committed bytes.

## 2.7.1

### fix(wizard): `/` must reach the setup page, and must carry the label's PIN

Two defects on the customer's very first hit. The device label's QR code points
at `/`, so both of them land a customer somewhere other than where the label
promised.

**The redirect could silently never fire.** `IndexView._route` is a
`cached_property` returning `ResourceRoute("GET", self.get, self)`: it binds
`self.get` at FIRST ACCESS and caches the finished route on the instance, and
`resolve()` touches it on every request. Any hit before this component finishes
setting up — a monitoring probe, a fleet poll, a browser, Home Assistant's own
startup traffic — freezes the ORIGINAL handler into the route, and re-assigning
`IndexView.get` on the class afterwards is a no-op: no error, no log line, the
redirect simply never happens. Whether it happens depends on startup timing, so
the defect appears and disappears between boots, which is why testing by hand
calls it fixed. Setup now drops the cached `_route` from the live IndexView
instances after patching, so the next access rebuilds it against the patched
function — correct whether we arrive early (nothing cached) or late (stale
route discarded).

**The redirect threw the scanned PIN away.** The label's QR code encodes
`/?pin=<pin>&device=<id>`, and the setup panel reads both back out of
`window.location` to auto-fill the six digits and name the unit. The redirect
answered with a bare `/greenautarky-setup.html`, so a customer who had just
scanned the code still had to read the PIN off the label and type it in — the
one thing the QR code exists to avoid. This was true on every device where the
redirect fired at all, including ones that looked healthy, because every check
asked only for the status and the path and never whether the parameters
survived. `/` now forwards `pin` and `device`. An allowlist, not a
pass-through: the query string is customer-controlled and lands in a `Location`
header, so only the two parameters the panel actually reads are carried over,
re-encoded rather than pasted.

Tests drive the real `homeassistant.components.frontend.IndexView` — a stub
would test our idea of Core rather than Core — and pin both directions: the
redirect must fire while the wizard is pending and must NOT fire once it is
completed, so a patch that always redirects cannot pass. The forwarding tests
pin the label's parameters through, the bare path when there is no query, and
that a header-injection or open-redirect shaped parameter is dropped.

## 2.7.0

### fix(dashboards): restrict an unassigned personal dashboard to masters (fail closed)

The per-view visibility reconcile now fails closed for a storage dashboard with no
`sub_user_dashboards` assignment. With no assignment the owner is unknown, so on a
managed device (masters configured) the board is visible to masters only — who can
reassign it — and a scoped resident sees a board only when it is explicitly assigned
to them. On an unmanaged device (no masters) visibility is left open, so the device's
sole user keeps access to their own board.

Tests: the reconcile test asserts the unassigned board is masters-only; a new test
pins the unmanaged-device carve-out.

## 2.6.0

### fix(setup): ensure `core.uuid` exists so a fresh device has an identity

Home Assistant creates `core.uuid` lazily — only the first time something calls
`instance_id.async_get()`. Nothing on a GA device ever asked, so a freshly
flashed, fully onboarded device shipped cloud telemetry with an EMPTY instance
id: all three identity sources (`core.uuid`, the HA analytics id, the reported
device id) came back blank, and the device was invisible under its own identity
in the fleet backends.

Setup now calls `instance_id.async_get(hass)` once in `_async_setup_common`,
right after the component decides it is the first load. That is the earliest GA
code that runs on every device, so the id is materialised before anything reads
it. The call is best-effort: if it raises, setup logs a warning and continues —
a missing instance id must never be able to stop the component coming up.

Guarded by two tests: one asserts setup requests the instance id (so `core.uuid`
gets created), one asserts setup still succeeds if the request fails.

## 2.5.0

### feat(rooms): split a room's identity from its type — `ref` + `kind`

`type` was doing two jobs at once: it CLASSIFIED a room and it was used verbatim
as the Home Assistant `area_id`. area_ids are unique, so a flat with two
bedrooms could not be expressed — the second overwrote the first, both rooms'
sensors landed in one area, and the endpoint answered 200 with no warning and no
test covering it.

`ref` now identifies (opaque, stable, becomes the area_id) and `kind`
classifies (a catalogue slug, carried as an HA label that ga_manager reads).
`kind_name` carries a human title only where the device's own derivation would
get it wrong. Backward compatible: `type` still means ref AND kind at once, so
nothing that works today breaks.

Three further changes that come with it, each because the old behaviour tied
identity to something that moves:

* **`_find_area` matches by ref only.** The name fallback made a room's identity
  depend on whatever the installer typed, so a rename could split one room into
  two or merge two into one.
* **The first sync sweeps the areas HA Core seeds by itself.** It runs AFTER
  creating, so the registry is never empty and `site_defaults` cannot re-seed
  into the gap. It is not `replace`: at first sync no resident exists, so
  nothing empty can be theirs. A room holding a device is never swept.
* **A lost ref map re-adopts instead of duplicating**, and a resident's rename
  survives that re-adoption.

Re-measured by the integrator rather than taken on trust: 9 tests fail against
the unchanged source — the ones describing two-rooms-of-one-kind, the label
carrier, the first-sync sweep and the re-adoption — and 181 pass with the
change.

`site_defaults.async_seed_default_areas` was deliberately NOT deleted. It looks
like dead code because Core seeds first on a fresh flash, but the tenant wipe
clears `core.area_registry` while leaving `.storage/onboarding` marked done — so
after a reset Core does not re-seed and the GA seeder is the only one that runs.
Removing it would have reintroduced the documented "a reset device came back
with ZERO rooms" defect.

## 2.4.0

### fix(onboarding): the account step is a dead end that leaks users

Two failures in one handler, both reachable by a dropped connection.

**The orphan.** `async_create_user` ran before `async_add_auth`. When the
username already existed the handler returned 400 and left the user it had just
created standing — credential-less, invisible to the wizard, counted by
nothing. Anything that stops the credential now also removes that user.

**The dead end.** The panel offers no way past the account step, so a resident
whose first attempt half-succeeded could only press the button again, and the
server answered 400 every time. If the username already belongs to someone, the
step now adopts that account and continues.

Measured on a bench device 2026-08-27: five attempts, thirteen users named
"resident", exactly one able to log in, and the device stuck at
`completed: false` with `account` already in `steps_done` — set up and locked
out. Onboarding is a flow a person walks once; it has to survive being walked
twice.

## 2.3.0 — 2026-08-25

### Added
- `POST /api/greenautarky_site/rooms/sync` — GACI pushes the flat's rooms in at
  installation and the component makes them real: it creates the areas and
  places the Zigbee devices in them by `ieee_address` (KB #184, ADR-0008).

  Replaces a GitHub Actions workflow that SSHed into the device as root to do
  the same thing, authenticated by a token compiled into the installer app.

  Merge is the only mode. GACI owns the rooms at installation; the resident owns
  them afterwards, so a `replace` mode would be a way to delete a resident's
  rooms from the cloud. A request asking for one is refused, not downgraded.

  Two details that are load-bearing rather than cosmetic:

  - A new area is created under the ENGLISH catalogue name so Home Assistant
    derives `area_id` from the type, then immediately renamed to the installer's
    name. `area_id` is fixed at creation and survives renames, so the id stays
    catalogue-shaped — which is the only thing the fleet-wide room type is
    derived from — while the resident sees a name in their own language.
  - Matching prefers `area_id == type` over the name. A freshly flashed device
    already carries living_room / kitchen / bedroom (measured on K31 after a
    reflash), so adopting those three is the normal case; matching on name first
    would have produced six rooms in every flat.

  A resident rename is reported as a single boolean. The new name is personal
  data and never leaves the device — the endpoint stores what GACI installed and
  compares, so the cloud can show "Wohnzimmer (renamed)" without ever learning
  what it was renamed to.

  No pseudonym here: `area_ref` is derived with a salt in ga_manager's add-on
  volume, which this container cannot read. This returns the plain `area_id` and
  ga_manager converts it before anything leaves the device.

## 2.2.0 — 2026-08-24
- **feat(home-model): one thermostat per room, derived rather than by hiding
  valves.** The home model now derives a single thermostat per room from the
  radiators in it, instead of presenting valves and hiding the ones that should
  not be touched. Cut together with `ga-heating` 0.2.0 — they are two halves of
  the same feature (room thermostats), and shipping one without the other ships
  it half-built. Released for canary testing, not as a fleet release.

## 2.1.1 — 2026-07-28
- **fix(scoping): registry filtering that actually installs, and actually
  filters.** A scoped sub-user had NO dashboard at all on rc36 — blank page.
  Two defects: the guard patched `connection.send_result`, which
  `ActiveConnection` forbids (`__slots__`), so every filtered command answered
  `unknown_error` and the frontend's registry collections stayed null, taking
  HA's own sidebar down with them; and even installed, the filter matched
  nothing, because registry handlers emit `json_fragment` / pre-serialised
  bytes while `_filter_result` deliberately keeps rows it cannot inspect — so
  the naive fix would have leaked the WHOLE registry to scoped users.
  The original handler now runs against a stand-in connection we own, and its
  output is normalised through HA's own encoder before filtering. Fail-soft:
  anything unexpected yields an empty result instead of raising.
  Verified on K0: a scoped user gets 58 entities / 2 devices / **2 areas** —
  exactly their two assigned rooms — against 176 / 24 / 6 for the master.
- **test:** the suite now asserts the invariant ("exactly the user's own rooms,
  no more AND no less") against a real `ActiveConnection`, and a browser test
  asserts a scoped user's dashboard actually renders. The previous tests drove
  a hand-written stub that permitted the very monkey-patch the real object
  forbids, and would have accepted an empty answer as readily as a correct one.

## 2.1.0 — 2026-07-27
- **feat(household): resident self-service reset — the Danger Zone** (KB #169).
  Two master-only actions, so a household can finally unmake itself instead of
  filing a ticket for an operator-only tenant wipe:
  - `POST /api/greenautarky_site/household/reset` — remove every sub-user of
    the calling master (accounts, persons, refresh tokens, parent map, room
    grants, personal dashboards, consents, that master's open invite PINs).
    Pure Core-side, no restart; the master, rooms, devices and automations
    survive. Recorder history is entity-bound and therefore NOT touched — only
    the site reset can remove it, and the UI copy says so.
  - `POST /api/greenautarky_site/site_reset/request` — file a tenant-wipe
    request for ga_manager (Core cannot stop Core). Returns 202; the addon
    re-validates and owns the WIPE/KEEP manifest.
  - `GET /api/greenautarky_site/site_reset/status` — marker still pending +
    the addon's last verdict.
- **The seam is a marker file** (`/config/ga/reset-request.json`, written
  atomically, nonce + `expires_at`), deliberately not an HTTP call with the
  addon's bearer token: that token has no scopes today, so handing it to Core
  would trade a `/config` read for full device control (OTA, docker exec). The
  marker grants exactly one capability — "ask for a wipe".
- **Fresh PIN gate**: `async_verify_pin_fresh()` re-reads the sticker PIN per
  attempt with its own backoff counters (`site_reset_pin_*`). The existing
  `_check_pin_verified` was NOT reusable — it reads the sticky `pin_verified`
  flag that stays true forever after onboarding, which would have waved any
  master session straight through to a wipe.
- **feat(site): German is the site default, and it is actually applied.**
  Nothing in the GA flow ever set `hass.config.language` — the wizard read a
  `language` field and dropped it on the floor (a literal no-op statement), so
  every device ran on HA's built-in `"en"`. Invisible most of the time, because
  the wizard, the strategy views and the master card are hard-coded German, but
  it decides every SERVER-side translation. New `SITE_DEFAULT_LANGUAGE = "de"`,
  applied in two places: `site_defaults.async_ensure_site_language()` at boot
  while onboarding is incomplete, and the wizard's create-user step (which now
  persists what it is sent, defaulting to German).
- **fix(rooms): a wiped device comes back with the DEFAULT rooms again.** HA
  creates its three default areas in exactly one place — its own onboarding
  step — and the tenant wipe deliberately keeps `.storage/onboarding` marked
  done (so the incoming tenant sees only the GA wizard) while wiping
  `core.area_registry` (room names are tenant data: a tenant can rename any
  room from the Verwalten tab, and "Omas Zimmer" says something about the
  household). Nothing then recreated them, so a reset device had ZERO rooms and
  the room-scoped dashboards had nothing to render.
  `site_defaults.async_seed_default_areas()` recreates Wohnzimmer / Küche /
  Schlafzimmer from HA's own `DEFAULT_AREAS` constant + translations, icons
  included. This is where the language mattered: the wipe removes
  `.storage/core.config` too, so without the default above the rooms would have
  come back as "Living Room".
- **fix(rooms): handle both shapes of HA's `DEFAULT_AREAS`.** 2025.11 (what
  the fleet runs) ships plain strings; 2026.2 (what the dev venv resolves)
  ships `DefaultArea(key, icon)`. Written against the venv only, the seeding
  silently degraded to the hardcoded fallback on every real device — the K31
  bench caught it, the test suite could not. Now normalised, with a
  parametrised test over both shapes.
- Both defaults are applied ONLY while GA onboarding is incomplete — a device
  is in that state exactly twice, fresh from the flasher and just after a
  reset. An operator who switched a live device to another language, or a
  tenant who deleted a room on purpose, is not overruled on the next restart.
- **refactor**: sub-user deletion extracted to `_async_remove_sub_user()` and
  shared by the single-user endpoint and the bulk reset, so the two can never
  drift on what "removed" means.

## 2.0.0 — 2026-07-23
- **feat!(rename): `greenautarky_onboarding` → `greenautarky_site`** (Odoo
  #574). The component is the deployment-SITE management plane (setup wizard +
  master/sub-users + room scoping + home_model) for homes AND offices — "site"
  is the einsatzneutral term. DOMAIN, `/api/greenautarky_site/*`,
  `.storage/greenautarky_site`, static prefix and the OCI artifact
  (`ghcr.io/greenautarky/greenautarky-site`) all renamed. **CLEAN BREAK — no
  alias routes** (canary-ring decision): callers (ga-frontend-bundle,
  ga_manager, fleet-manager `GA_COMPONENTS`, OS bake `version.yaml` + e2e
  suites, wizard frontend source) move in the same rollout wave.
  `/api/ga_remote_login` and the HTML page paths are unchanged.
- **One-time storage migration**: `.storage/greenautarky_onboarding` is MOVED
  to `.storage/greenautarky_site` on first boot (envelope key rewritten, old
  file deleted — one source of truth; a stale copy would hold personal data
  the tenant-wipe could miss). Without it a provisioned device would re-enter
  the wizard and lose its sub-user maps.
- **refactor(structure): the 2243-line `http.py` monolith is gone.** New
  layout: `onboarding/` (wizard, pin, password_reset) · `household/` (masters,
  sub_users, dashboards_admin) · `scoping/` (rooms, entity_scope, leak_guard)
  · `store.py` · `console_login.py` · `consent_views.py`. Pure code moves
  (AST-verified identical bodies); the old http↔rooms import cycle is
  structurally gone (shared accessors live in `store.py`/`household.masters`).
- **docs**: new `docs/ARCHITECTURE.md` (the plane's map, request→scope→model
  flow, seams table) + `docs/API.md` (every endpoint: method, auth, payload —
  AST-extracted from code truth); README layout + SECURITY refs updated; the
  root docstring now describes the site plane.
- Wizard frontend bundle: hardcoded `/api` + static path literals renamed in
  the built JS, SHA256SUMS regenerated (1085 files). The bundle SOURCE
  (frontend fork) needs the same rename before the next rebuild — BUILD.md.

## 1.9.0 — 2026-07-23
- feat(scoping): server-side home model (Odoo #569). New
  `GET /api/greenautarky_onboarding/home_model` computes the READY, already-
  scoped, states-validated dashboard model with the server's full `hass` and
  returns only entities the calling user can actually see — a live state AND
  (for a scoped sub-user) `user.permissions.check_entity(read)`. The ga-home
  strategy (ga-frontend-bundle 1.6.0) now renders straight from it instead of
  re-deriving rooms/entities/scope in the browser from the device+entity
  registries. That client re-derivation crashed for a room-scoped sub-user: the
  leak-guard-filtered registry lists entities absent from the user's scoped
  `hass.states` (e.g. a device `update.*` config entity) → a tile read
  `hass.states[id]` = null → the whole board never rendered (K0, 2026-07-22).
  Nothing null can now reach a card. The endpoint re-runs `async_scope_for` per
  call and never trusts the client. Seam pinned from both ends (test_home_model_*
  here + test_seam_*_read_verbatim in the bundle).

## 1.8.0 — 2026-07-21
- change(privacy): entity scoping is now **default ON** (Odoo #516). It only
  ever restricts a real sub-user (reconcile iterates the sub_users map — empty
  => no-op; admins/owner/master bypass), so arming it by default costs nothing
  on a device without sub-users, and it is the fail-CLOSED choice: a new
  sub-user sees nothing until the master grants rooms rather than the whole
  house until restricted. Only an UNSET flag defaults on — the admin toggle
  still disables it explicitly. Convergence of pre-existing / old devices onto
  this state = Odoo #560 (separate session).

## 1.7.0 — 2026-07-20
- feat(privacy): Stage B increment 3 — close the last leak, REST
  `GET /api/history/period` (Odoo #516). `HistoryPeriodView.get` has no entity
  permission check, so a scoped sub-user could read any entity's history over
  REST even with every websocket path closed. The guard class-patches `get`
  (idempotent) to reduce the REQUIRED `filter_entity_id` to the entities the
  user may read (empty → `[]`), delegating untouched for admins and every
  non-scoped user. Logbook has no REST view; REST states/call_service are
  already Stage-A-enforced. With inc 1–3 the room-scoping boundary is airtight.

## 1.6.1 — 2026-07-20
- fix(console-login): read the HMAC secret off the event loop.
  `GAConsoleLoginView.get()` called `_read_console_secret()` (a synchronous
  `Path.read_text`) directly in the async handler, which HA's
  `homeassistant.util.loop` blocking-call detector flags on every
  `/api/ga_remote_login` hit. It now runs in an executor via
  `hass.async_add_executor_job`; `hass` is resolved once at the top of the
  handler (the duplicate later lookup is removed). No behaviour change — the
  missing-secret path still returns 503, a bad signature still 403.

## 1.6.0 — 2026-07-20
- feat(privacy): Stage B increment 2 — the streaming variants. For a
  room-scoped sub-user, `history/stream` and `logbook/event_stream` requests
  are PRUNED to permitted entities before delegation (deny when nothing
  remains); a whole-home `logbook/event_stream` (no entity/device filter) gets
  the permitted entity list injected, so the logbook panel keeps working —
  scoped to their rooms. Completes the #516 leak surface.

## 1.5.0 — 2026-07-20
- feat(privacy): Stage B leak-guard (Odoo #516). Closes the read paths Core
  does not check against the Stage-A entity policy for a room-scoped sub-user:
  `render_template` is denied; `history/history_during_period`,
  `logbook/get_events` and the entity/device/area registry-list commands have
  their results filtered to permitted entities via
  `user.permissions.check_entity`. Installed at boot alongside Stage A;
  idempotent and a pass-through for admins and every non-scoped user, so it is
  safe with scoping OFF (the default). Streaming variants (`history/stream`,
  `logbook/event_stream`) are increment 2. Design: docs/STAGE-B-LEAK-WRAPPER.md.

# Changelog

## 1.4.0 — 2026-07-20
- feat(rooms): Stage A entity scoping — native per-user room boundary (Odoo #516, PR #17).
  Sub-users with assigned rooms get an HA-native per-entity read/control policy
  (get_states / subscribe_entities / call_service / REST). **Default OFF** — enable via
  admin view `/api/greenautarky_onboarding/entity_scoping`. Known Stage-B gaps
  (history/logbook/template) documented in Odoo #516.
- style: ruff fixes (unused noqa, import sort).

## 1.3.0 — 2026-07-14

### feat(rooms): room-scoped dashboards — the master grants ROOMS, the dashboard is generated

The master no longer hands out dashboards; he grants **rooms**. Each user's dashboard is
generated in the browser on every load, from the rooms he may see — by the `ga-home`
Lovelace strategy (ga-frontend-bundle 1.1.0), which asks the new `my_rooms` endpoint who
the logged-in user is and what he may see.

There is exactly ONE dashboard on the device: HA's default Overview, whose stored config
becomes nothing but `{"strategy": {"type": "custom:ga-home"}}`. That panel is the only
one HA cannot remove or hide, so we own its config instead of fighting it.

No per-user dashboard is stored anymore ⇒ no panel registration, no boot re-registration,
no per-view `visible` reconcile — and none of the orphan-board failure modes that class
of code had (the 1.2.2 fix removes the symptom; this removes the cause).

The scope decision is made server-side and returned WITH its reason:

    no master AND no sub-users -> all    (device was never put into household mode)
    master / admin             -> all
    IS a sub-user              -> rooms  (empty grant = honest empty state)
    tenant without a parent    -> all    (legacy device; it is his house)

Only a real sub-user is ever restricted. Most of the fleet has neither a master flag nor
a single HA area — such a device MUST keep showing its whole house.

⚠️ Presentation scoping, not isolation: HA serves every entity to any authenticated
non-admin over the WebSocket API. Measured on K0: a non-admin `get_states` returns all
212 entities.

New: `GET /api/greenautarky_onboarding/my_rooms`,
`POST /api/greenautarky_onboarding/sub_user/assign_room`.


## 1.2.2 — 2026-07-13

### fix(sub-user): removal deletes the personal dashboard (privacy leak)

Removing a sub-user left their auto-created personal dashboard orphaned —
and because the removal also cleared the matrix entry, the visibility
reconcile STRIPPED the per-view `visible` list, making the removed user's
private board visible to EVERYONE (found live on K0, KB #149 §5a).
`sub_user/remove` now deletes the board entirely: frontend panel, lovelace
config store, and both bookkeeping entries (idempotent branch included).
Regression test asserts every trace is gone.

## 1.2.1 — 2026-07-11

### fix(bundle): join/setup wizard UI repaired — dedicated compilation on the component mount (#512)

The vendored wizard bundle only shipped the entry chunk; every code-split
`import()` (ha-form field renderers etc.) requested `/frontend_latest/…`
from the STOCK Core and 404'd — the account-creation step rendered no
name/password fields, so a customer with an invite PIN could not join via
the browser (caught by the new Playwright e2e tier's #512 regression gate).

- Frontend fork `2d0609e2e`: new `gulp build-ga-wizard` — a DEDICATED
  compilation for the wizard entry whose publicPath is the component's own
  static mount (`/greenautarky_onboarding_static/frontend_{latest,es5}/`).
  Its output dirs contain exactly the wizard's chunk set.
- `build_bundle.sh --regen` vendors the whole compilation dirs (complete by
  construction; no source maps — dev-only, ~20 MB) and the component serves
  them as directory statics on its mount. No collision with the stock
  Core's `/frontend_latest` is possible anymore.
- Legacy per-file registrations kept so a pre-#512 HTML keeps working
  during the transition.
- Bundle produced by the produce-bundle CI workflow (runner-built, not
  locally). A single-chunk variant was tried first and OOM-killed 7–16 GB
  hosts; the dedicated-compilation approach keeps the app build's proven
  memory profile.

## 1.2.0 — 2026-07-11

### feat(sub-user): personal dashboards — auto-created per user (ADR-0006 matrix)

Every tenant user now gets a personal storage dashboard, automatically:

- **create_user (onboarding account step)**: the auto-elected master gets
  `ga-home-<name>` seeded with a welcome view, assigned in the
  `sub_user_dashboards` matrix, per-view `visible` reconciled.
- **sub_user/join**: every joining sub-user gets the same treatment —
  visible to them + the masters only.
- **Boot**: component-owned dashboards are re-registered on
  EVENT_HOMEASSISTANT_STARTED (runtime panels don't survive restarts), and
  masters/sub-users that predate this feature are **backfilled**
  (self-healing; skips admins/inactive users; no-op without masters).
- Dashboards are component-owned (LovelaceStorage + panel registered by us,
  like lovelace treats YAML dashboards) because the running
  `DashboardsCollection` is unreachable from a custom component and a second
  collection instance would clobber user-created dashboards. Trade-off:
  they don't appear in Settings → Dashboards; managed via the master console.
- Best-effort everywhere: dashboard failures never break user creation.

### test: device + e2e tiers

- `tests/device` (`-m device`): invite → join → auto-dashboard → panel
  serves, against a REAL canary via the HA HTTP API (env-gated, self-cleaning).
- `tests/e2e` (`-m e2e`): the same use-case driven through a real browser
  (Playwright) — master console → join page → sub-user sees their board.
- CI runs `-m 'not device and not e2e'`; manual `device-tests` workflow for
  a mesh-attached self-hosted runner. See `tests/device/README.md`.

## 1.0.5 — 2026-07-08

### feat(build): reproducible frontend-bundle producer + #498 copy fixes

The wizard's `frontend_bundle/` was a hand-captured snapshot that had drifted
from the frontend source (the telemetry 3-tier redesign + copy fixes never
reached devices). This release ships the bundle **committed + content-hashed**, decoupled from
the archived frontend fork:

- `frontend_bundle/` now carries a freshly built bundle + `SHA256SUMS` +
  `BUILD-INFO.txt`. The bytes are the source of truth.
- `scripts/build_bundle.sh --check` verifies the committed bytes against
  `SHA256SUMS` **offline** (no fork clone/build). `--hash` recomputes the
  manifest; `--regen` is an optional local rebuild from source.
- `release.yml` + `ci.yml` run `--check` on a fresh checkout, so a
  stale/frozen or tampered bundle fails the build.

- **Real GreenAutarky logo**: the placeholder "GA" circle + the HA favicon (shown on every step header) are replaced by the official CI logo (inline data-URIs); user-facing wordmark is now "GreenAutarky".

The rebuilt bytes include the Odoo #498 onboarding copy pass (consistent
Siezen, real umlauts, grammar/button/link fixes, German "Fertig" instead of
the leaked English "Next") **and** the telemetry 3-tier redesign that had been
stranded in source. See ga-ihost-docs ADR (generic component delivery) + KB #143.
## 1.1.0 — 2026-07-09

### feat(sub-user): Datenschutz consent at join + orphan-disable on master revocation (ADR-0006 open points, best-effort)

Best-effort closure of two ADR-0006 open points, **provisional pending the
privacy review** (implemented so the review can adjust, not so it is
pre-empted):

- **Sub-user consent capture at join.** A sub-user is a separate data subject;
  the join previously asked only invite-PIN + password (+ display name). The
  wizard's join mode now shows a **required Datenschutz checkbox** (link to
  <https://greenautarky.com/datenschutz>; the consent text notes that a profile
  without location data is created — the empty linked Person). Enforced
  **server-side** too: `sub_user/join` rejects without `datenschutz_consent`
  (400), so the UI is never the only gate. The consent is **recorded durably**
  (who = the sub-user id / when / policy version / policy URL) under
  `state["sub_users"][<uid>]["consent"]["datenschutz"]` in the onboarding Store
  (`.storage/greenautarky_onboarding`) — alongside the parent bookkeeping, so
  the review can audit or relocate it. `SUB_USER_CONSENT_VERSION` (const.py)
  triggers re-consent when bumped.
- **Orphaned sub-users on master revocation → DISABLE, never delete.**
  Un-flagging a master via `sub_user/set_master` now sets `is_active=False` on
  that master's sub-users (accounts, Persons and dashboard assignments are
  kept — fully reversible; response reports `disabled_sub_users`). Provisional
  policy: the review still owns the final fate (keep-disabled / reassign /
  delete). **Known gap:** the production revocation path (ga-fleet-manager
  rewriting `/config/ga/ga-master-users.json` directly) does not notify this
  component — that path needs its own reconcile hook (follow-up for the
  ga_manager / fleet-manager stream). Deliberately NOT wired to startup
  flag-file reads: a transient missing/malformed file reads as "no masters"
  (fail-closed) and must not mass-disable a household.
- **Storage decision (best-effort):** matrix/parent/consent state **stays in
  the onboarding Store** (`.storage/greenautarky_onboarding`); the master
  *authorization* flag stays a plain file at `/config/ga/ga-master-users.json`
  (per ADR-0006). Moving the Store to a `/config/ga/` plain file was assessed
  and rejected for now: the Store is written from ~10 code paths and a plain
  file would be writable by every `config:rw` add-on — worse for consent-record
  integrity, not better. Documented for the privacy review to bless or move.

Frontend: the wizard bundle is rebuilt from branch `ga/subuser-join-consent`
(off `ga/onboarding-498-plus-subuser`); `frontend.lock.yaml` ref updated.
5 new tests (consent required server-side / consent recorded / revoke disables
own children only / no-op on never-flagged) — 51 total.

### fix(sub-user): flag read off the event loop (canary finding)

Canary smoke test on K7 (real HA 2025.11.3) surfaced a blocking-call warning:
`_read_master_user_ids` did `path.read_text()` in the event loop. Added
`_async_is_master` + wrapped every in-loop flag read in
`hass.async_add_executor_job`; `_require_master` is now async. The full authed
flow (set_master → invite → join → assign_dashboard → rename_area) verified
end-to-end on-device. **Known gap (not a code fix):** GA OS does not load the
`person` integration, so the join's linked-Person creation is skipped (User +
parent still correct) — pending a design decision (ship `person`, or accept
User-only).

### feat(sub-user): master management plane — prototype (ADR-0006)

Builds on the join foundation. Scoped, master-authenticated, in-process
privileged ops (HA's Lovelace write WS is admin-only, so a Non-Admin master
cannot do these from the browser — the component does):

- `POST .../sub_user/set_master` — **admin-only** add/remove the master flag in
  `/config/ga/ga-master-users.json` (prototype/manual provisioning; production
  writes this via ga_manager).
- `GET .../sub_user/list` — master-gated; returns the master's own sub-users +
  available dashboards + areas.
- `POST .../sub_user/assign_dashboard` — master-gated, parent-enforced; updates
  the `[sub-user × dashboard]` matrix and reconciles native **per-view
  `visible`** (assigned sub-users + masters visible; empty → stripped).
- `POST .../sub_user/rename_area` — master-gated room rename via the area
  registry.
- `GET /greenautarky-master` — prototype Master console page (the production UI
  is a Lovelace custom card in ga-frontend-bundle).

**Entity (sensor) rename is intentionally deferred.** 9 new tests (set_master
admin-gate, master-gated list scoped to own children, dashboard assign +
real `visible` reconcile against a LovelaceStorage, room rename). Not deployed —
privacy-review-gated.

### feat(sub-user): household sub-user join foundation (ADR-0006)

First slice of the Master-User Management Plane. A "Master-User" (a HA
Non-Admin flagged in `/config/ga/ga-master-users.json`, written by ga_manager
— read-only here, fail-closed) can mint **one-time, TTL-bounded invite PINs**.
Sub-users self-register via the **same link**, post-completion, through a new
**repeatable** route (not gated on `completed`, unlike the one-shot device
wizard), entering only **invite-PIN + password + display name**.

On redeem we mirror native HA onboarding: create a **Non-Admin** user
(`GROUP_ID_USER`) **and a linked Person** (empty — no `device_trackers`, so no
location; presence stays opt-in), auto-link the new user to the **issuing
master** (parent map in the onboarding Store), and consume the invite. Bad
invite attempts hit an exponential backoff; a revoked master invalidates
pending invites.

New endpoints: `POST /api/greenautarky_onboarding/sub_user/invite`
(master-only, authenticated), `GET /greenautarky-join` (page),
`POST /api/greenautarky_onboarding/sub_user/join` (invite-gated). Dashboard
assignment + the scoped management ops are a later increment (see ADR-0006).

Not deployed — design is privacy-review-gated before any device rollout.
## 1.0.4 — 2026-06-24

### feat(led): customer LED on/off endpoint (`GALedConfigView`)

New `GET`/`POST /api/greenautarky_onboarding/led` endpoint that reads and
persists a `led_disabled` preference into the onboarding HA Store
(`.storage/greenautarky_onboarding`). ga_manager's status-LED driver
(ga_manager 0.53.0) reads this flag and sets the iHost ring to `Off` when
the customer turns the status LED off; otherwise it drives the ring to
reflect device state (starting/connected/error). Settable any time
post-install (no onboarding-completion guard). The GACI app POSTs here
from its LED toggle.

## 1.0.3 — 2026-06-09

### Security — onboarding PIN moved to /config/.storage/

The physical-access PIN that gates wizard sign-up + password recovery
was stored at `/config/ga-onboarding-pin` in v1.0.0..1.0.2. That path
is readable by any Home Assistant addon that declares
`map: [config:rw]` in its `config.yaml` — a real exfil risk, and the
same threat-model issue that drove the v1.0.1 console-login secret move.

This release:

- Moves the PIN file from `/config/ga-onboarding-pin` to
  `/config/.storage/greenautarky_secrets/onboarding_pin` (= same
  directory used since v1.0.1 for the console-login HMAC secret).
- Adds an idempotent migration that runs once at integration setup
  (`_migrate_legacy_pin`), copies the legacy file over, removes it,
  and `chmod`s the new file 0600.
- If both files exist (= operator wrote the new one manually after a
  PIN rotation), the legacy file is removed and the new one preserved.
- Best-effort: a permission failure logs a warning, does NOT block
  integration setup. The `pin_required` view will reflect "no PIN" if
  the file ends up unreadable — operator can fix permissions.

The `.storage/` location is convention-private to HA Core. Addons that
respect HA's convention (= the overwhelming majority) won't see it
even with `[config:rw]`. Technically the only filesystem barrier
remains the same as before — but the convention drops the risk to
"deliberately misbehaving addon" instead of "any addon with config
access."

### Companion changes outside this repo
- `ha-operating-system` `tests/ga_tests/e2e_user_flows/test.sh` ships
  in the same Buildroot OS image that pins this release; its PIN_FILE
  path moved to the new location in the same commit.
- `ha-operating-system` `version.yaml` pins this release for the next
  OS build (BOSv1.2.8).

## 1.0.2 — 2026-06-09

### Fixed — missing Store migration handler crashed setup
Setup of `greenautarky_onboarding` crashed with `NotImplementedError`
out of `homeassistant.helpers.storage._async_migrate_func` whenever a
v1 storage entry existed on disk. The integration shipped
`STORAGE_VERSION=2` and a `_migrate_v1_to_v2()` helper, but never wired
the helper into the `Store` class — HA's base implementation just raises
when it sees a stale version.

A new `_MigratableStore(Store)` subclass now overrides
`_async_migrate_func` to call `_migrate_v1_to_v2` for any `<2` major
version. `_async_setup_common` constructs that subclass instead of the
bare `Store`.

Caught by the new on-device E2E suite
`tests/ga_tests/e2e_user_flows/test.sh` on K31 BOSv1.2.6 (2026-06-09):
the suite wrote a v1 state file to simulate a fresh-provisioned device,
which exposed the missing migration handler.

## 1.0.1 — 2026-06-08

### Security
- **Move console-login HMAC secret to the HA-Core-only `/config/`** —
  previously stored at `/share/ga/console-login-secret`, which is
  mounted into every customer-installed addon (HACS or otherwise). Any
  addon could have read the secret and minted valid auto-login URLs
  for the device. The new path is
  `/config/.storage/greenautarky_secrets/console_login_secret` (0600,
  inside the HA Core container — not visible to addons).
- **Auto-migration on first boot of 1.0.1+** — `_migrate_legacy_console_secret`
  runs at integration setup, copies the legacy file into the new
  location, chmods it to 0600, and unlinks the legacy file so it can no
  longer be read from `/share/`. Idempotent (no-op if already migrated).
  Failure to migrate logs a warning, does NOT block setup — operators
  see a 503 from the auto-login view until they finish the move.
- Operator follow-up: re-issue the secret via fleet-manager → ga_manager
  converge if devices in the wild may have had it exfiltrated. The new
  location is also where fresh devices receive their seed.

## 1.0.0 — 2026-06-05 (planned)

Initial extraction of `greenautarky_onboarding` from
`ha-operating-system/buildroot-external/rootfs-overlay/...` into its own
repo, paired with the move to a Tier-2 component pattern (see
[ha-operating-system docs / decoupling proposal]).

### Carried over from the rootfs-overlay version
- Wizard flow (PIN → GDPR → Account → Telemetry → Ethernet → Complete).
- `GAPasswordReset*` views — PIN-gated tenant-user password reset
  (admin accounts explicitly protected).
- `GAOnboardingPageView`, `GAAdminBypassView`, status/GDPR/Telemetry/
  Ethernet/Complete/CreateUser/Reset/PinVerify views.
- `GAConsoleLoginView` — signed-token operator auto-login (shipped
  2026-06-05 from `feat/console-login-view`).
- `_hide_default_ha_panels` — drops `energy`/`logbook`/`history`/
  `media-browser`/`todo`/`map` from the sidebar.
- `_patch_index_view_for_wizard_redirect` — server-side `/` →
  `/greenautarky-setup.html` while wizard is incomplete.
- GDPR consent tracking + repair-issue helpers.

### Not yet
- Option D (custom login page + recovery flow) — target `1.1.0`.
- Secret refactor `/share/` → `/config/.storage/` — target `1.0.1`.

### Architectural notes
- Stops shipping the integration through two paths (the legacy
  `greenautarky/ha-core` fork copy is now deprecated; the rootfs-overlay
  copy will be removed once `ha-operating-system` consumes the OCI
  artifact published by this repo's release CI).
- Tests no longer require building the full OS image — `pytest tests/`
  runs in seconds against `pytest-homeassistant-custom-component`
  fixtures.
