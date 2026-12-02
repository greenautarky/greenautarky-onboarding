# HTTP API — `greenautarky_site`

*Generated from code truth 2026-07-23 (every `HomeAssistantView` in the
package; url/methods/auth extracted via AST — see the table's source modules).
Auth column: "token" = `requires_auth = True` (HA bearer token of the calling
user); "open" = `requires_auth = False` (endpoint does its own gating — PIN,
one-shot-onboarding, HMAC token — noted per row).*

Base prefix for JSON endpoints: **`/api/greenautarky_site`**. HTML pages are
top-level paths. `hass.callApi("get", "greenautarky_site/x")` from frontend JS.

## Onboarding wizard (`onboarding/wizard.py`, `pin.py`)

| Method+Path | Auth | What |
|---|---|---|
| GET `/greenautarky-setup` | open | The wizard HTML page (redirect target while onboarding incomplete). |
| GET `/admin` | open | Admin shortcut that bypasses the wizard redirect. |
| GET `/api/greenautarky_site/status` | open | Wizard progress. Allow-listed fields only (`completed`, `tenant_mode`, `gdpr_accepted`, `steps_done`, `pin_required`, `pin_provisioned`, `pin_verified` = this browser's session). Polled by the wizard + e2e. |
| POST `/api/greenautarky_site/verify_pin` | open (PIN is the gate; exponential backoff) | Verify the 6-digit device-sticker PIN. |
| POST `/api/greenautarky_site/gdpr` | open (pre-completion only) | Record GDPR consent step. |
| POST `/api/greenautarky_site/telemetry` | open (pre-completion only) | Record telemetry consent choice. |
| POST `/api/greenautarky_site/ethernet` | open (pre-completion only) | Record Ethernet consent choice. Turning it on is carried out by the device (see Ethernet choice in Settings below); if the device does not do it the answer is 500 and the consent is already recorded, as before. |
| GET+POST `/api/greenautarky_site/led` | open | Read/set the iHost status-LED preference (ga_manager applies it). |
| POST `/api/greenautarky_site/create_user` | open (ONE-SHOT: 403 `already_completed` after onboarding) | Create the initial tenant account. Same address again (with its password): adopted. A DIFFERENT address after this run already created one: 409 `account_exists` + masked `hint` + `replaceable`, nothing created. With `"replace_account": true` AND a PIN verified in this run (device has a PIN file; wizard not completed) AND the run's account having been created by the wizard itself (never an adopted, admin, owner or foreign user): the old user, its credential, Person and personal dashboard are deleted and the new account is created. No PIN verified in this run, no PIN file on the device (403 `pin_not_provisioned`) or after completion: refused, nothing deleted. |
| POST `/api/greenautarky_site/complete` | open (pre-completion only) | Mark onboarding complete (registers panel teardown etc.). 409 `consent_missing` until a current GDPR consent is recorded. |
| POST `/api/greenautarky_site/reset` | **token** (admin) | Reset wizard state so onboarding re-runs for a NEW resident. Before: kept `consents`, the telemetry preferences and `pin_verified`. After: clears `consents`, sets the `greenautarky_telemetry` preferences back to the wizard defaults (Tier 1 on, Tier 2 off) and `pin_verified` to false (PIN file and attempt counters untouched). Response `{"status":"ok","telemetry_reset":"reset"\|"absent"}`. A telemetry failure changes nothing (500, `telemetry_reset_failed`); a component older than 0.2.4 is a loud 500 `telemetry_component_outdated` (telemetry could not be reset, update the component) and changes nothing; a failure saving the wizard state after a successful telemetry reset leaves telemetry reset and returns 500 `state_save_failed`; retry is idempotent. A caller that needs a consent, a telemetry choice or the PIN proof redoes it. |

## Ethernet choice in Settings (`ethernet_settings.py`, `ethernet_host.py`)

Master or admin only (403 otherwise); the household's Einstellungen page uses it. Same consent record and same notice text and version as the wizard's Ethernet step.

| Method+Path | Auth | What |
|---|---|---|
| GET `/api/greenautarky_site/ethernet_settings` | token (master/admin) | `notice` (`version`, `text.de/en` — word for word the wizard's Ethernet step), `withdraw_warning`, `consent` (`value`, `version`, `accepted_at` or null), and what the device says NOW: `host` (`ok`/`unavailable`), `enabled`, `can_disable`, and — when the switch is locked — `reason` + `reason_text.de/en`. |
| POST `/api/greenautarky_site/ethernet_settings` | token (master/admin) | Body `{"enable_ethernet": true\|false}` (a real boolean, else 400). On: the device switches Ethernet on, then the consent is recorded. Off (withdrawal): the device decides. 200 and the consent recorded as `value: false` only if it switched off; **409** with `reason` when refused (no mobile connection set up, no working alternative connection measured right now, operator-fixed, or the alternative did not survive the switch and Ethernet was switched back on) — nothing is recorded then; **503** `host_unavailable` when the device does not answer — nothing changed, nothing recorded; 502 when the device failed to switch it on. |

The withdrawal rule lives on the device, where the connection is measured, and is not repeated here: a card that hides its switch is not the guard, and neither is this route's own opinion. Core cannot run host commands, so it files `ga/ga-ethernet-request.json` and reads `ga/ga-ethernet-result.json` (`ethernet_host.py`).

## Password reset (`onboarding/password_reset.py`)

| Method+Path | Auth | What |
|---|---|---|
| GET `/greenautarky-password-reset` | open | The reset HTML page. |
| POST `/api/greenautarky_site/password_reset/users` | open (PIN-gated, rate-limited) | List resettable (non-admin) users after PIN proof. |
| POST `/api/greenautarky_site/password_reset` | open (PIN-gated, rate-limited) | Reset a tenant user's password. Admin accounts are refused. |

The login page's stock "Forgot password?" link (`/auth/authorize`) is pointed at
`/greenautarky-password-reset` on devices that have an onboarding PIN
(`onboarding/forgot_password_link.py`, ADR-0040). Without a PIN the stock link
stays.

## Consent re-confirmation (`consent_views.py`)

| Method+Path | Auth | What |
|---|---|---|
| GET `/greenautarky-consent` | open | Consent re-confirmation HTML page. |
| GET `/api/greenautarky_site/consent/status` | token | Which consent types are outdated for the caller. |
| POST `/api/greenautarky_site/consent/accept` | token | Accept a consent type at its current version. |

## Console login (`console_login.py`)

| Method+Path | Auth | What |
|---|---|---|
| GET `/api/ga_remote_login` | open (HMAC-signed single-use token, 5-min TTL, nonce replay guard) | Fleet-manager-minted operator auto-login. **Path deliberately NOT domain-prefixed** — unchanged by the #574 rename; fleet-manager mints these URLs. |

## Household — master + sub-users (`household/`)

All master-gated endpoints re-check the master allowlist server-side
(`_require_master`); the frontend's hiding of the Verwalten view is UI only.

| Method+Path | Auth | What |
|---|---|---|
| POST `/api/greenautarky_site/sub_user/invite` | token (master) | Mint a one-time invite PIN (TTL'd, hashed at rest). |
| GET `/greenautarky-join` | open | The join-mode wizard HTML page. |
| POST `/api/greenautarky_site/sub_user/join` | open (invite PIN is the gate) | Redeem invite → creates non-admin HA user + linked Person + personal dashboard. Body: `{invite_pin, name, password, datenschutz_consent: true}`. |
| GET `/api/greenautarky_site/sub_user/list` | token (master) | The master's sub-users + dashboards + areas (feeds ga-master-card). |
| POST `/api/greenautarky_site/sub_user/set_master` | token (admin) | Add/remove a user in the master allowlist. |
| POST `/api/greenautarky_site/sub_user/set_enabled` | token (master) | Enable/disable a sub-user's login. |
| POST `/api/greenautarky_site/sub_user/remove` | token (master) | Permanently remove one of the master's OWN sub-users (+ Person + dashboard). |
| POST `/api/greenautarky_site/sub_user/assign_dashboard` | token (master) | Assign/unassign a dashboard to a sub-user (visibility reconcile). |
| POST `/api/greenautarky_site/sub_user/rename_area` | token (master) | Rename a room via the area registry. |
| GET `/greenautarky-master` | open (page; data endpoints are master-gated) | Prototype master console HTML page. |

## Scoping (`scoping/rooms.py`)

| Method+Path | Auth | What |
|---|---|---|
| GET `/api/greenautarky_site/my_rooms` | token | `{scope, reason, areas, areas_exist, is_master}` for the CALLER. The scope decision, with its reason. |
| GET `/api/greenautarky_site/home_model` | token | The READY, scoped, states-validated dashboard model (#569): `{scope, reason, is_master, user_name, areas_exist, rooms[], roomless?}`. Per room: `{area_id, name, climate[], lights[], switches[], temps[], hums[], batts[]}`. **This shape is a pinned contract with ga-frontend-bundle** — change it only with the paired consumer tests. |
| POST `/api/greenautarky_site/sub_user/assign_room` | token (master) | Grant/revoke ONE room for ONE of the master's own sub-users: `{sub_user_id, area_id, assigned}`. Triggers Stage-A permission recompile. |
| GET+POST `/api/greenautarky_site/entity_scoping` | token (admin) | Read/toggle the entity-scoping flag (default ON since 1.8.0; only an UNSET flag defaults on). |

## Error conventions

- `403` — gate failed: onboarding already completed (`create_user`), PIN
  missing/wrong, caller is not master/admin.
- `400` — malformed/missing body fields (field names above are exact; the join
  endpoint's are `invite_pin` and `datenschutz_consent`).
- `429`-style backoff is expressed as 403 + retry-after payload on PIN routes.

## Renamed from `greenautarky_onboarding` (2.0.0, #574)

Clean break, no aliases: every `/api/greenautarky_onboarding/*` path above
became `/api/greenautarky_site/*` in 2.0.0. Callers (ga-frontend-bundle,
ga_manager, OS e2e suites) move in the same rollout wave. `/api/ga_remote_login`
and the HTML page paths (`/greenautarky-setup`, `/greenautarky-join`, …) are
unchanged.
