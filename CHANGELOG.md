# Changelog

All notable changes to the Kwikset Smart Locks integration for Home Assistant are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project uses [SimVer](https://simversion.github.io/) from 0.9.0: until 1.0.0 the middle number moves for a breaking change and the last for everything else. Older releases are left as they were numbered.

## [0.9.0] - 2026-12-23

A ground-up rewrite on aiokwikset 0.9. Upgrade in place: entity IDs, automations and, for nearly everyone, the sign-in carry over. Read [MIGRATION.md](MIGRATION.md) before upgrading.

### Breaking changes

- **"Save password" and silent re-login removed.** The stored password is deleted from the entry. Tokens renew by themselves, and reauthentication covers the rest.
- **Some entries sign in again once:** those still at entry version 1–4 (created by 0.3.x or older and never run on 0.4.0 or later since), and any whose stored tokens are incomplete.
- **`kwikset.delete_all_access_codes` removed.** It always failed: a lock must keep at least one access code.
- **Admin only:** the actions that change a lock, its access codes or the home's shared users (`create_access_code`, `edit_access_code`, `enable_access_code`, `disable_access_code`, `delete_access_code`, `invite_user`, `update_user`, `delete_user`, `set_autolock`) run only for a Home Assistant administrator.
- **Slots are 1–250.** Edit, enable, disable and delete refuse slot 0, and every action refuses slots above 250. `create_access_code` still reads 0 as the lowest free slot.
- **Access code names** must be 2–14 characters, and a new PIN may not start with `999999` or with the same 4 digits as a PIN Home Assistant already sent to that lock.
- **One-time 24-hour codes need `start_date`**, also when enabling or disabling one 0.8 created.
- **`create_access_code` refuses a slot that already has a record.** Use `edit_access_code` for it.
- **Enabling or disabling a slot with no record**, with its code given, now records it, so the Access codes sensor counts it.
- **The custom "authentication expired" repair issue** is removed; Home Assistant's own reauthentication issue replaces it.
- **The lock event's method attribute is `method`**, no longer `event_type`, which now holds `locked`, `unlocked` or `jammed`.
- **The Shared users sensor** moves from one lock's device to a new device for the home. Its entity ID stays.
- **The `kwikset_new_device` bus event** is no longer fired.
- **Entity names** are in sentence case and follow the glossary: Home user count is now Shared users, Access Code Count Access codes, Auto Lock Auto-lock, and Secure Screen, Lock Event and the Last Lock … sensors lose their capitals. Entity IDs stay.
- **The lock event fires only for a lock, unlock or jam.** 0.8 fired `locked` for any history event it didn't recognise.
- **Minimum Home Assistant 2026.12.3.**

### Deprecated

- **`kwikset.set_autolock`** still works, but each call logs a warning and raises a repair issue. Use each lock's Auto-lock switch and Auto-lock delay select. It will be removed in 0.10.0.

### Added

- **Secure mode** switch (enabled) and **Double-tap** switch (disabled by default).
- **Auto-lock delay** select (15 s to 25 minutes), which also works while auto-lock is off.
- **Keypad brightness** select (disabled by default).
- **Door** binary sensor, for locks that report a door position.
- **Refresh lock status** button (disabled by default), which asks the lock to report now; Kwikset allows it once per 15 minutes per lock.
- **A device for each home**, holding the Shared users sensor, which now updates within seconds of a change to who the home is shared with.
- **`kwikset.list_users`** also returns each user's state (such as pending), their locks and their schedule type, alongside 0.8's name, email and access level.
- **Codes created in the Kwikset app** are recorded as soon as the lock reports them, and a code the lock stores in another slot than the one asked for is followed there.
- **`kwikset.get_history`** returns a lock's latest events (up to 200) as the Kwikset app lists them: what happened, how, who did it and when, including from before Home Assistant started. The README shows how to list them on a dashboard.
- **`method_short` on the lock event**: `manual`, `keypad`, `app` or `unknown`, as the Kwikset app shortens the method, translated. `method` keeps Kwikset's own text.
- **Access codes the lock fails to store or delete** are noticed: the lock's failure report logs a warning, a code it never stored is no longer counted, and a code it failed to delete is recorded again.

### Changed

- **aiokwikset 0.9.0**: one sign-in with tokens it refreshes itself, typed models and one live-update connection.
- **Lock status after a command** shows the expected status at once, confirmed by a live update or, after 30 seconds, by one refresh.
- **New and removed locks** follow the home's device list on every refresh, without the 5-minute discovery timer.
- **Lock commands name Home Assistant**: they tell Kwikset they come from `HomeAsst`, in place of the library's `apikwik`.
- **Commands are never retried**, since one that may have reached the lock must not be sent twice. A refused command fails at once with the reason the cloud gave.
- **Setup and reauthentication** have one verification-code step with a "Send a new code" option, in place of the SMS or email choice.
- **Live updates** now also carry the door position and the new settings. Polling stays the backup it was in 0.8: every 15 minutes while live updates are connected, at the refresh interval while they reconnect.
- **Diagnostics** dump each model's raw payload, with tokens, email addresses, names, phone numbers, serial numbers, IDs, PINs and code names redacted, and say whether live updates are connected.

### Fixed

- **Connectivity sensor**: 0.8 read a key the cloud never sent over polling, so only live updates moved it; polling now reads it too.
- **The lock event's type**: `locked`, `unlocked` and `jammed` now show in the event type attribute, which 0.8's method attribute hid.
- **The Shared users sensor** no longer leaves with a lock that leaves the home.
- **Deleting an access code** no longer counts codes the lock hasn't confirmed yet, so the lock's last stored code can't be deleted while a new one is still being sent.
- **A renamed lock or new firmware** now shows on the lock's device without a restart.
- **A lock whose details can't be read** no longer makes the whole home unavailable; only diagnostics use them.
- **The lock event fires an event Kwikset lists out of order** (a second behind a newer one), once.

### Removed

- The "Save password" option, `kwikset.delete_all_access_codes`, the `kwikset_new_device` event and the custom authentication repair issue (see Breaking changes).
- The 5-minute device discovery timer, the retry wrapper around library calls, and the parsers that guessed at codes created in the app.
- `IMPLEMENTATION_SUMMARY.md`, `INTEGRATION_QUALITY_SCALE.md`, `DYNAMIC_DEVICE_DISCOVERY.md`, `QUICK_START.md` and `RELEASE_NOTES.md`, which described the 0.8 code. README covers what is still true.

---

## [0.8.0] - 2026-12-22

### Changed
- **Minimum Home Assistant version** is now **2026.12.0** (**breaking**). Users on older Home Assistant versions should stay on 0.7.x. (2025.8.0 was previously required for `OptionsFlowWithReload`.)
  - Home Assistant 2026.10 replaced `voluptuous` with `probatio` as its validation engine, and `config_flow.py` and `services.py` now import `probatio` directly, as core integrations do ([#131](https://github.com/explosivo22/kwikset-ha/issues/131)). This clears the 12 `mypy` `arg-type` errors against the new Home Assistant types and no longer relies on the `voluptuous` compatibility shim.
  - The tests now use `pytest-homeassistant`, the test package Home Assistant publishes with every release since 2026.11, in place of the retired `pytest-homeassistant-custom-component` (last built for 2026.10.4). There is no 2026.10 build of it, so 2026.12 is the oldest release the tests run on.
- CI and development target Python 3.14.2 and Home Assistant 2026.12.2. A weekly canary runs the tests against the newest Home Assistant beta.
- **aiokwikset 0.8.1** (0.8.0 for the items below): 0.8.1 adds the `homes_v2` device list used for lock state.
- **aiokwikset 0.8.0**: Login, MFA and token refresh now go through the Kwikset auth broker, the same service the official Kwikset and Weiser apps use. Weiser (Canada) accounts can log in. Existing entries keep working without reauthentication.
- Backup-region tokens held by the library are now stored in the config entry (optional `conf_*_secondary` keys, redacted in diagnostics) and restored on startup. Entries created earlier simply have none, so no migration is needed.
- Removed obsolete `# type: ignore[attr-defined]` comments now that the library is typed.

### Added
- **Connectivity binary sensor**: New diagnostic `binary_sensor.<device_name>_connectivity` shows whether the lock is connected and stays available while the lock is offline.

### Fixed
- **Offline lock reported as locked** ([#127](https://github.com/explosivo22/kwikset-ha/issues/127)): When a lock lost power (for example dead batteries) the Kwikset cloud kept returning its last known door state, so Home Assistant showed "locked" and an unlock attempt sat in "unlocking" for 30 seconds before reverting. The integration now reads the lock's `connectivitystatus` (from polling and websocket events). While the lock is offline every entity is `unavailable` and lock/unlock raises a translated `lock_offline` error. One warning is logged when the lock goes offline and one message when it returns, followed by an immediate refresh. A missing or unrecognized value is treated as online.
- **Setup stuck on "Verification Code Delivery"**: With the aiokwikset 0.8.0 auth broker, every login sends a fresh verification code. The setup flow logged in a second time after the code was verified, so it asked for the delivery method again and invalidated the code just entered. The flow now goes straight to home selection after MFA. The SMS option also sent `sms` instead of the `phone` value the library requires, which was rejected.
- **Update listener deprecation** ([#129](https://github.com/explosivo22/kwikset-ha/issues/129)): Home Assistant warns that integrations with an update listener that does not schedule a reload will stop working in 2026.12.0. The options flow now uses `OptionsFlowWithReload` and the update listener is removed, so changing the refresh interval reloads the entry (which briefly reconnects the websocket).
- **Expired login not reported during device discovery** (refs [#133](https://github.com/explosivo22/kwikset-ha/issues/133)): The 5-minute check for added or removed locks only logged a traceback when the Kwikset cloud rejected the token (`403 Forbidden`), so Home Assistant never asked you to sign in again. It now tries the stored password first, then raises the reauthentication repair and starts reauth, as setup and polling already do. Connection errors during this check log one warning and one recovery message instead of a traceback every five minutes, and the one-time warning for a failed lock history fetch now names the error.
- **Lock stuck at "unlocked" while the Kwikset app shows Locked** (refs [#133](https://github.com/explosivo22/kwikset-ha/issues/133)): The integration took the lock state from `doorstatus` on each lock's `devices_v2` record, a field that can stay at `Unlocked` after the lock has locked. The official app shows `lockstatus` from the home's `homes_v2` device list instead, and now so does the integration. One call covers every lock in the home and is shared between them, so polling makes at most about two extra requests per interval, whatever the number of locks. A command clears the shared list so the follow-up refresh reads the new state. If the list can't be fetched or doesn't include a lock, the integration falls back to `doorstatus` and logs one warning, plus one message when it recovers. Real-time websocket updates are unchanged.
- **Rejected lock commands looked like they worked** (refs [#133](https://github.com/explosivo22/kwikset-ha/issues/133)): aiokwikset 0.8.0 reports a command the Kwikset cloud refuses as a failed result instead of raising an error, and the integration ignored that result. A refused lock or unlock sat in "locking" or "unlocking" for 30 seconds and then went back. Lock, unlock and the LED, audio, secure screen and auto-lock settings now raise a translated error straight away, and the cloud's reason is logged as a warning.
- **Deprecated device registry lookup**: Replaced `device_registry.async_get_device` with `async_get_device_by_identifier` when removing devices that disappear from the account.

---

## [0.7.1] - 2026-04-27

### Fixed
- **Config flow hang on slow/unreachable Cognito** ([#122](https://github.com/explosivo22/kwikset-ha/issues/122)): When AWS Cognito was slow or a network path was broken, the synchronous boto3 calls inside `aiokwikset` would block a Home Assistant executor thread for ~10 minutes (boto3's default 60s connect/read timeouts × 5 retries), leaving the config flow spinning indefinitely and producing a `SyncWorker is still running at shutdown` warning pointing into `_authenticate_srp`. The `asyncio.timeout` wrapper around `async_login` could not cancel the in-flight executor work.

### Changed
- **aiokwikset**: Bumped to **0.7.3**, which:
  - Caps boto3 Cognito calls at `connect_timeout=10s`, `read_timeout=15s`, `max_attempts=2` — worst-case auth attempt is now ~50s instead of ~10 min.
  - Surfaces botocore `ConnectTimeoutError`, `ReadTimeoutError`, and `EndpointConnectionError` as `KwiksetConnectionError` from all auth code paths (login, MFA response, custom-challenge code request, token refresh) so the integration's existing connection-error handling (`cannot_connect`, `ConfigEntryNotReady`) kicks in instead of `unknown`.

---

## [0.4.0] - 2025-12-03

### ⚠️ BREAKING CHANGES

- **Folder Rename**: The integration folder has been renamed from `custom_components/kwikset-ha` to `custom_components/kwikset` to follow Home Assistant's domain naming conventions
  - **HACS cannot automatically upgrade** from v0.3.x to v0.4.0
  - **Manual migration required** - see [MIGRATION.md](MIGRATION.md) for detailed instructions
  - The old `kwikset-ha` folder must be manually deleted before installing v0.4.0
  - Your automations and entity IDs will continue to work after migration (domain is unchanged)

### Added
- **Migration Guide**: Comprehensive [MIGRATION.md](MIGRATION.md) with step-by-step upgrade instructions
- **Platinum Quality Scale**: Full platinum tier compliance achieved
  - `inject_websession`: Now passes Home Assistant's aiohttp session to the API client
- **Comprehensive CHANGELOG.md**: Full version history documentation
- **Enhanced README.md**: Complete documentation with breaking change notice

### Changed
- **Folder Structure**: `custom_components/kwikset-ha/` → `custom_components/kwikset/`
- **Quality Scale**: Updated from Gold to Platinum tier
- **aiokwikset**: Updated to version 0.4.0 with websession injection support

### Fixed
- Domain and folder name mismatch that could cause issues with future Home Assistant updates

---

## [0.3.5] - 2025-01-15

### Added
- **Platinum Quality Scale Compliance**: Full architectural refactor for platinum tier
  - `runtime_data` pattern with typed `KwiksetRuntimeData` dataclass
  - `py.typed` marker for strict typing compliance
  - Comprehensive type annotations throughout
- **Proactive Token Refresh**: JWT tokens are now refreshed 5 minutes before expiry
  - Prevents authentication failures during normal operations
  - Tokens are parsed to extract expiration time
  - Refreshed tokens are persisted to config entry
- **Retry Logic**: All API operations now have retry logic
  - `MAX_RETRY_ATTEMPTS = 3` with exponential backoff
  - `RETRY_DELAY_SECONDS = 2` between retries
  - Proper error categorization (auth vs transient)
- **Stale Device Tracking**: Automatic removal of devices that disappear from account
  - `known_devices` tracking in `KwiksetRuntimeData`
  - Devices removed from API are removed from device registry
- **Dynamic Device Discovery**: New devices are automatically discovered
  - 5-minute periodic polling for new/removed devices
  - Bus events notify platforms of new devices
  - No integration reload required
- **Reconfigure Flow**: Trigger device discovery without full re-setup
- **Translation Key Support**: All entities use `_attr_translation_key` for localization
- **Comprehensive Diagnostics**: Full diagnostic data with sensitive info redaction

### Changed
- Migrated from `hass.data[DOMAIN]` to `entry.runtime_data` pattern
- Entities now use `CoordinatorEntity` base class
- All API calls routed through coordinator with retry logic
- Switch entities use entity descriptions for data-driven approach
- Improved error handling with `HomeAssistantError` and translation keys

### Fixed
- Token persistence across Home Assistant restarts
- Race conditions in concurrent API calls
- Entity unavailability detection via coordinator status

---

## [0.3.4] - 2024-12-01

### Added
- Multi-Factor Authentication (MFA) support in config flow
  - Software token (authenticator app) support
  - SMS verification support
  - MFA support during reauthentication
- Options flow for configurable polling interval (15-60 seconds)
- Config entry migrations (version 1 → 4)

### Changed
- Default polling interval changed from 60s to 30s
- Moved refresh interval from `entry.data` to `entry.options`

### Fixed
- Duplicate config entries for same home
- Token refresh failing after HA restart

---

## [0.3.3] - 2024-11-01

### Added
- Reauthentication flow for expired tokens
- Battery sensor with diagnostic category
- LED, Audio, and Secure Screen switches
- `PARALLEL_UPDATES = 1` to prevent API rate limiting

### Changed
- Improved entity naming with `_attr_has_entity_name = True`
- Better error messages in config flow

---

## [0.3.2] - 2024-10-01

### Added
- Support for multiple Kwikset homes
- Home selection step in config flow
- Device registry integration with proper identifiers

### Changed
- Config entry unique_id now uses home_id
- Improved logging throughout

---

## [0.3.1] - 2024-09-01

### Fixed
- API connection handling improvements
- Better error recovery on network failures

---

## [0.3.0] - 2024-08-01

### Added
- Initial async refactor using `aiokwikset` library
- DataUpdateCoordinator pattern for device polling
- Basic lock/unlock functionality
- HACS custom repository support

### Changed
- Complete rewrite from synchronous to asynchronous architecture
- Migrated from requests to aiohttp via aiokwikset

---

## [0.2.x] - 2024-01-01 to 2024-07-01

### Note
Legacy versions using synchronous API calls. Not recommended for use.

---

## [0.1.x] - 2023-01-01 to 2023-12-31

### Note
Initial development versions. Proof of concept only.

---

## Fork History

This integration was originally created by [@explosivo22](https://github.com/explosivo22) as a custom component for Home Assistant to control Kwikset smart locks via the unofficial cloud API.

### Key Milestones

| Date | Version | Milestone |
|------|---------|-----------|
| 2023 | 0.1.x | Initial development and proof of concept |
| 2024 | 0.2.x | Basic functionality with synchronous API |
| 2024-08 | 0.3.0 | Complete async rewrite with aiokwikset library |
| 2024-10 | 0.3.2 | Multi-home support |
| 2024-11 | 0.3.3 | Platform expansion (sensors, switches) |
| 2024-12 | 0.3.4 | MFA support and options flow |
| 2025-01 | 0.3.5 | Platinum Quality Scale compliance |

### Contributors

- [@explosivo22](https://github.com/explosivo22) - Original author and maintainer

---

## Quality Scale Progression

| Tier | Status | Date Achieved |
|------|--------|---------------|
| Bronze | ✅ Complete | 2024-08 |
| Silver | ✅ Complete | 2024-11 |
| Gold | ✅ Complete | 2024-12 |
| Platinum | 🔄 In Progress | - |

### Platinum Blockers

1. **`inject_websession`**: The `aiokwikset` library creates its own `aiohttp.ClientSession` internally. Achieving full platinum compliance requires upstream library modification to accept a session parameter.

---

[0.9.0]: https://github.com/explosivo22/kwikset-ha/compare/0.8.0...0.9.0
[0.4.0]: https://github.com/explosivo22/kwikset-ha/compare/v0.3.5...v0.4.0
[0.3.5]: https://github.com/explosivo22/kwikset-ha/compare/v0.3.4...v0.3.5
[0.3.4]: https://github.com/explosivo22/kwikset-ha/compare/v0.3.3...v0.3.4
[0.3.3]: https://github.com/explosivo22/kwikset-ha/compare/v0.3.2...v0.3.3
[0.3.2]: https://github.com/explosivo22/kwikset-ha/compare/v0.3.1...v0.3.2
[0.3.1]: https://github.com/explosivo22/kwikset-ha/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/explosivo22/kwikset-ha/releases/tag/v0.3.0
