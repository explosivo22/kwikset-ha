# Coding standards

The rules every change to kwikset-ha follows. Target: **Home Assistant 2026.12.3**, **Python 3.14**, quality scale **Platinum**. Where this file and older code or docs disagree, this file wins. Vocabulary is in [GLOSSARY.md](GLOSSARY.md); architecture decisions are in [docs/adr/](docs/adr/).

The rules come from Home Assistant core itself: its `pyproject.toml` and `mypy.ini` at tag 2026.12.3, the [style guide](https://contributors.home-assistant.io/core/development/style/), the [quality scale rules](https://contributors.home-assistant.io/core/quality-scale/rules/), the [developer blog](https://contributors.home-assistant.io/blog/) through 2026-12-18, and the installed 2026.12.x source. Where we copy a core setting, we copy it unchanged, so a reader who knows core knows this repo.

## 1. Python

- **Python 3.14 only.** `requires-python = ">=3.14.2"`, the same floor as core.
- **No `from __future__ import annotations`.** Python 3.14 evaluates annotations lazily (PEP 649/749), so forward references need no quotes. Core bans the import through ruff, and so do we.
- **Modern syntax only** (pyupgrade, `UP`):
  - `type X = ...` aliases and `class Foo[T]:` generics (PEP 695)
  - `X | None`, never `Optional[X]`
  - builtin generics (`list[str]`)
  - `collections.abc` for `Callable`, `Mapping` and the like
- **`@override` (PEP 698)** on every method that overrides a base class: entity properties, `_async_update_data`, `_handle_coordinator_update`, flow steps. Core's mypy enables `explicit-override`, so a missing `@override` is a type error.
- **Enums** are `StrEnum` or `IntEnum`. Compare library enums by member (`status is LockStatus.LOCKED`), never by their string or number.
- **Dataclasses** carry related values (`@dataclass(frozen=True, slots=True, kw_only=True)` unless mutation is needed). Never use a bare tuple or dict for a structured value.
- **Time:** aware datetimes only (`homeassistant.util.dt`), never `datetime.utcnow()` or a naive `datetime.now()`.
- **No `assert` at runtime.** Python strips asserts under `-O`. Use them in tests, or under `if TYPE_CHECKING:` to narrow a type.
- **`TYPE_CHECKING` imports** only to break an import cycle. Python 3.14 doesn't need them for speed. Core leaves the TC001–TC003 rules off because guarded imports break `patch()`.

## 2. Formatting and lint

- **`ruff format`** formats, and **`ruff check`** lints with core's rule set. `pyproject.toml` and `tests/ruff.toml` copy core's ruff settings unchanged at the pinned HA version. Each deviation from core carries a comment in the file saying why; that comment is its only documentation.
- **When the HA pin moves**, run `python script/diff_core_config.py "$(script/core_checkout.sh)"` and copy what it reports. It knows our deviations, so it reports only real drift.
- **No blanket `# noqa` or `# type: ignore`.** Each one names its code (`ignore-without-code` is on) and has a comment saying why.

## 3. Typing

- **`mypy --strict` must pass, and CI blocks on it** (Platinum `strict-typing`). `[tool.mypy]` copies core's global `[mypy]` settings the same way as the ruff settings (§2): unchanged, deviations commented, checked by `diff_core_config.py`.
- **`deprecated` is an error code**, so mypy fails on any HA or library API marked `@deprecated`. That is how deprecations are kept out.
- **Tests are typed too:** every fixture and test parameter (`hass: HomeAssistant`, `mock_client: AsyncMock`).
- `Any` only at a real boundary (a `ServiceCall`'s data, diagnostics output), never to quiet the checker.
- The package ships `py.typed`; aiokwikset ships its own.

## 4. Package layout

`custom_components/kwikset/`. Core's `common-modules` rule fixes where the coordinator and base entity go.

| Module | Holds |
|---|---|
| `__init__.py` | `async_setup` (actions), `async_setup_entry`, `async_unload_entry`, `async_migrate_entry`, `async_remove_config_entry_device`, `PLATFORMS` |
| `const.py` | constants used by more than one module (a constant used by one module stays in it) |
| `coordinator.py` | the Home coordinator, its data types and `type KwiksetConfigEntry = ConfigEntry[KwiksetRuntimeData]` |
| `entity.py` | `KwiksetEntity`, the base entity |
| `config_flow.py` | config, reauth, reconfigure and options flows |
| `access_codes.py` | Access code records and their `Store` |
| `services.py` | action schemas and handlers |
| `diagnostics.py` | config entry diagnostics |
| one file per platform | `binary_sensor.py`, `button.py`, `event.py`, `lock.py`, `select.py`, `sensor.py`, `switch.py` |
| `manifest.json`, `strings.json`, `icons.json`, `services.yaml`, `quality_scale.yaml`, `translations/`, `brand/` | metadata, translations and brand images |

- **The `brand/` folder** keeps the icon and logo in the integration (supported since HA 2026.3).
- **`manifest.json`** fills in `integration_type: "hub"` (one config entry, many Locks) and `iot_class: "cloud_push"`. It also fills `categories` and `connectivity` (`["cloud"]`) where hassfest accepts them for custom integrations.
- **No `.gitignore` inside the integration** (core style rule).

## 5. Setup, runtime data and unload

- **Entry functions return `None`** (core since 2026.11): `async_setup_entry`, `async_unload_entry` and `async_migrate_entry` succeed by returning and fail by raising.
  - `ConfigEntryNotReady`: try again later.
  - `ConfigEntryAuthFailed`: start reauth.
  - `ConfigEntryError`: give up.

  Every raise carries a `translation_domain` and `translation_key`. Unload is `await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)`.
- **Runtime state lives in `entry.runtime_data`**, a typed dataclass: client, auth, user and coordinator. There is no `hass.data[DOMAIN]`. Anything that must outlive one setup attempt uses a typed `HassKey`.
- **Test before setup:** the first refresh (`async_config_entry_first_refresh`) runs before platforms are forwarded.
- **Cleanup:** every listener, subscription and timer is registered through `entry.async_on_unload`. HA also runs these callbacks when `async_setup_entry` raises, so cleanup registered before the first library call covers a failed setup too. Background work runs through `entry.async_create_background_task`, never a bare `asyncio.create_task`; `tests/test_conventions.py` fails on the others. Two HA helpers start work outside the entry: a `Debouncer`'s function (with `background=True` it uses HA's own background task) and an `async_call_later` callback, so each hands lasting work to the entry's background task.
- **Unload order is not guaranteed.** HA starts each `async_on_unload` callback as its own task, last registered first, so coroutine callbacks run concurrently. Don't rely on (or document) one finishing before the next starts.
- **HTTP:** HA's shared session (`async_get_clientsession(hass)`) goes to both `KwiksetAuth` and `KwiksetClient` (Platinum `inject-websession`).

## 6. Coordinator

- **One coordinator per Home** ([ADR 0001](docs/adr/0001-one-coordinator-per-home.md)): `DataUpdateCoordinator[KwiksetHomeData]` with `config_entry=entry`.
- **Data** is a frozen dataclass keyed by device ID. It holds aiokwikset models, not dicts. Entities read the models' attributes.
- **One-time loading** goes in `_async_setup`, which runs during the first refresh.
- **Live updates** go through `async_set_updated_data`, with a new data object (no mutating in place). `always_update=False`, because the models compare by value.
  - `async_set_updated_data` notifies listeners even when nothing changed, so skip it when the folded data equals the old.
  - It also cancels a refresh that `async_request_refresh` only scheduled because it was inside its cooldown. A refresh that must happen (catching up after a reconnect, confirming a command) uses `async_refresh`.
- **Live updates cover the whole account.** `subscribe_device` delivers every Home's Locks, so an event for a device ID this Home doesn't hold is another Home's and is ignored, except `AddDevice`, which only a fresh device list can place.
- **Errors** raise `UpdateFailed` with a translation key. An unreachable cloud raises **`UpdateFailedUnreachable`** (2026.12), so it logs at info level. `ConfigEntryAuthFailed` covers refused tokens. The coordinator already logs once on failure and once on recovery, so we add no log of our own (Silver `log-when-unavailable`).
- **No retry loops and no `asyncio.timeout` around library calls.** The library times out every request, refreshes on 401/403, and never resends a command.

## 7. Entities

- **Base class:** `KwiksetEntity(CoordinatorEntity[KwiksetCoordinator])` sets `_attr_has_entity_name = True`, `_attr_unique_id = f"{device_id}_{key}"` and the device info.
- **Device info** is a `DeviceInfo(...)` dataclass, with `identifiers={(DOMAIN, device_id)}`, manufacturer, model, `model_id`, `serial_number`, `sw_version` and name.
  - No dict-style access; it is deprecated in 2026.12 and stops working in 2027.12.
  - No `ATTR_*` device-info constants from `homeassistant.const`; they are deprecated in 2026.12.
  - A device belongs to exactly one config entry (2026.7).
- **Entity descriptions** are `@dataclass(frozen=True, kw_only=True)` subclasses of the platform's description, which is the form core uses. They hold a `value_fn` (and `exists_fn` where a Lock may not support the feature) and live in a module-level tuple.
- **Every entity** sets a `translation_key` (and nothing else names it), a `device_class` where one fits, and an `entity_category` (`CONFIG` or `DIAGNOSTIC`) unless it is primary. Entities few people need set `entity_registry_enabled_default=False`.
- **Icons** live in `icons.json`, never in `_attr_icon`.
- **State:** use `_attr_*` attributes, set in `_handle_coordinator_update`. Write a property only when the value has to be computed when it's read.
- **One write per change:** an action writes each state change once, in order (`unlocking`, then `unlocked`). No write in between may show the old state again, even for a moment: automations trigger on every write. A command's change to a Lock's settings is shown with `coordinator.async_apply_command(before, after)`, which applies only the fields the command changed to the Lock as it is after the await; the coordinator's `_async_set_device` is private (ruff `SLF001`) so a device copied before the await can't replace one a live update changed meanwhile.
- **Availability:** `available` is `super().available`, the Lock is in the coordinator's data, and the cloud doesn't report the Lock offline (HA's `entity-unavailable` rule: a last value shown after the device went offline is lying). The connectivity sensor alone stays available while the Lock is offline, so it can show why the rest are unavailable.
- **Switches** return `bool` (a `None` from the library becomes `False`). Unknown state never reads as on.
- **Units** come from the `UnitOf*` enums (`UnitOfRatio.PERCENTAGE` for battery), not the bare constants.
- **Platforms** set `PARALLEL_UPDATES = 1` (writes go to one cloud; Silver `parallel-updates`). Read-only platforms set `0`.
- **`async_setup_entry` in each platform** takes `AddConfigEntryEntitiesCallback`. It adds entities for the Locks it knows, and registers a coordinator listener that adds entities for new device IDs (Gold `dynamic-devices`).
- **Event entities** call `_trigger_event` with a type listed in `event_types`, then `async_write_ha_state()`.
  - Event attributes never use the key `event_type`: HA merges them over its own event type attribute.
  - An entity that fires from read-back data (history) remembers the newest event it has seen and never moves back to an older one, so a stale read can't fire an event twice. A test replays a stale read between two current ones.

## 8. Config flow

- **`VERSION` and `MINOR_VERSION` are both set.** A data change bumps `VERSION` and adds a step to `async_migrate_entry`. The migration raises `ConfigEntry*` exceptions rather than returning `False`.
- **Unique ID:** `await self.async_set_unique_id(home_id)`, then `self._abort_if_unique_id_configured()`. Reauth and reconfigure use `_abort_if_unique_id_mismatch()`. When the account signed in lacks the entry's Home, set the unique ID to `None`; the mismatch check then aborts.
- **Reauth and reconfigure** use `self._get_reauth_entry()` / `self._get_reconfigure_entry()` and finish with `self.async_update_reload_and_abort(entry, data_updates=...)`.
- **Options flow** subclasses `OptionsFlowWithReload`. No update listener that also reloads (an error since 2026.12).
- **Every `async_show_form` and `async_show_menu` passes `step_id`.** Leaving it out is deprecated and stops working in 2027.5.
- **No advanced-mode checks** (`show_advanced_options` is deprecated). Use `section()` or conditionally visible fields instead.
- **Schemas** use `probatio.Schema` with HA selectors. Secrets are marked `probatio.Secret` where the form takes a password.
- **Errors** map to the keys `invalid_auth`, `invalid_mfa`, `cannot_connect` and `unknown`. Only the last `except` of a step may catch `Exception`: it logs with `_LOGGER.exception` and shows `unknown`.
- **Abort reasons** that HA translates centrally (`reauth_successful`, `reconfigure_successful`, `already_in_progress`; since 2026.10) are not repeated in our `strings.json`. hassfest flags duplicates. `already_configured` is not among them, so it stays in ours.

## 9. Actions

- **Registration:** `async_setup` registers the actions once, not per entry (Bronze `action-setup`), and declares `CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)`. Actions that change locks, codes or users go through `async_register_admin_service`.
- **Schemas** are `probatio.Schema`. Don't check input again once the schema has validated it.
- **Failures:** bad input raises `ServiceValidationError`, and so does a refusal the integration or library makes before sending anything (a request inside the library's interval, a setting whose state the cloud didn't report). A failure on the cloud's side raises `HomeAssistantError`. Both carry `translation_domain` and `translation_key` and are not also logged (Silver `action-exceptions`, Gold `exception-translations`).
- **Response data:** actions that return data declare `SupportsResponse.OPTIONAL` or `ONLY`.
- **Every action and field** is in `services.yaml` with a selector, and in `strings.json` under `services`. Fields that depend on another field use the conditional-visibility keys from 2027.1, once the HA pin reaches it.
- **Deprecating an action:** it keeps working, logs a warning on each call, and raises a repair issue (`is_fixable=False`, `severity=WARNING`, `breaks_in_ha_version` omitted because we are not core, `config_entry_id` set). Its removal is planned for the next breaking release.

## 10. Errors, logging and repairs

- **Library exceptions** map to HA exceptions in one place per layer, as in the [spec's table](docs/specs/0.9.0-rewrite.md#runtime-architecture). Catch only what can happen (no bare `except Exception` outside the config-flow case above), and keep `try` blocks small.
- **Logging:**
  - Each module has `_LOGGER = logging.getLogger(__name__)`.
  - Messages use `%s` arguments, never f-strings, and don't end with a period or repeat "Kwikset".
  - `debug` is for anything not meant for the user. `warning` means it works but not fully. `error` means the user must act.
  - **Never log** tokens, passwords, MFA codes, PINs or email addresses.
- **Reauth:** raise `ConfigEntryAuthFailed`, or call `entry.async_start_reauth(hass)` outside a refresh. HA creates its own `config_entry_reauth` repair issue, so we create none for auth.
- **Repair issues** we raise ourselves carry `config_entry_id`. Sets of issues are reconciled with `ir.async_refresh_issues(...)` instead of deleting and recreating them. Repair flows start with `context=RepairsFlowContext(issue_id=...)`.
- **Diagnostics** redact with `async_redact_data` (tokens, email, PINs, names, home ID). They declare `ISSUE_KEYS_TO_REDACT` if any of our repair issues carry personal data.

## 11. Translations

- Every user-facing string lives in `strings.json`: entity names and states, exceptions, config-flow text, actions and repair issues. All 15 files in `translations/` have the same keys. After changing `strings.json`, run `python script/sync_translations.py`: it copies English wherever a translation is missing and lists those keys. Translate the short text a user reads in place (entity names and states, selector options, field names, exception messages, config-flow titles, labels and errors) into all 14 languages; descriptions (of actions, fields, flow steps and repair issues) may stay English.
- Placeholders are named (`{name}`). Values a user should not translate (URLs, codes) are passed as placeholders.

## 12. Async and I/O

- **Everything on the event loop is async.** Blocking I/O, including the first import of a heavy module when needed, runs in `hass.async_add_executor_job`.
- **Callbacks:** functions that run on the event loop without awaiting are decorated `@callback`.
- **Stores:** `Store[T]` with a version, and a `minor_version` / `_async_migrate_func` when the schema changes. Write with `async_delay_save` for frequent changes and `async_save` for user actions.

## 13. Tests

- **Packages:** `pytest-homeassistant` pinned to the HA minimum (`[bluetooth]` extra). Helpers come from `pytest_homeassistant.common`, snapshots from `syrupy` (`snapshot_platform` for entities, plus diagnostics), and time control from `freezegun`.
- **Mocking:** the library boundary is mocked, and nothing below it.
  - `KwiksetAuth` and `KwiksetClient` are `AsyncMock`s with `spec=` the real class, returning **real aiokwikset models** built with `from_api` from the library's wire fixtures (`tests/common.py`).
  - Live updates are tested by calling the captured subscription callback with real `DeviceEvent`s.
  - Patch targets are where our code imports from.
- **Shape:** tests set up the integration through `MockConfigEntry.add_to_hass` and `hass.config_entries.async_setup`, and assert on states, the registries and action results. They don't reach into coordinator internals. Each test has a docstring.
- **Coverage:** `pytest --cov=custom_components.kwikset --cov-branch` with `fail_under = 95` for every module (Silver `test-coverage`). coverage.py's `fail_under` checks only the total, so `script/check_coverage.py` holds each module to it from the JSON report. The config flow is covered 100%, including recovery from each error (Bronze `config-flow-test-coverage`).
- **No deprecation sneaks in:** an autouse fixture fails any test that logs HA's "Detected that custom integration 'kwikset' …" usage report. `pytest.ini` ignores a warning only by its message and the third-party module raising it, never a whole category, so ours always show.
- **No setup fails unnoticed:** another autouse fixture fails any test in which a config entry fails to set up or migrate, since HA only logs it. A test that checks such a failure carries `@pytest.mark.expect_setup_error`. Conventions that are fixed patterns (log message style, `probatio.Secret` on password and code fields, `[0-9]` rather than `\d` in schema patterns, background work tied to the entry, identifiers free of GLOSSARY.md's Avoid words, and tests that never touch `.coordinator`) are checked by `tests/test_conventions.py`.
- **Time:** `init_integration` takes `freezer`, so the clock is frozen before setup. A test that moves time takes `freezer` too; a timer scheduled before the clock froze reads as overdue and fires at once.
- **Migrations:** each config entry version (v1–v6) and the Store version have a test.

## 14. Versioning, docs and review

- **SimVer** ([simversion.github.io](https://simversion.github.io/)):
  - Until the first feature-complete release the version is `0.MAJOR.UPDATE`. `1.0.0` is the first feature-complete release; after it the version is `MAJOR.MINOR.PATCH`.
  - In 0.x, MAJOR (the middle number) moves only for a breaking change; UPDATE (the last number) moves for everything else: fixes, compatible features, docs.
  - From 1.0, MAJOR is for breaking changes, MINOR for compatible features, PATCH for fixes and docs.
  - MAJOR never moves for a compatible change. Deprecating is not breaking; removing is.
  - No pre-release identifiers (`-alpha`, `b1`) and no tags for unstable releases. Pre-release work lives on a branch; only a tag marks a release.
  - The version lives in `manifest.json`. It, `CHANGELOG.md` and the git tag agree.
  - Older tags with SemVer-style bumps are left as they are.
- **`quality_scale.yaml`** states every rule as `done` or `exempt` with a reason, and changes in the same PR as the code that changes the rule. On a branch that rebuilds the integration (the 0.9.0 rewrite), a rule may be `todo` while the slice that meets it is open, with a comment naming that slice. A `todo` rule blocks the release: the version is not tagged until every rule is `done` or `exempt` at Platinum.
- **README** covers each feature, entity, action and known limitation (the Gold `docs-*` rules). Each breaking change is in CHANGELOG and MIGRATION.md.
- **On the 0.9.0 rewrite**, a change users will notice against 0.8.0 (an attribute, unit, class, default, device or entity name they rely on) goes into the spec's Breaking changes table in the same PR; slice 8 builds CHANGELOG and MIGRATION.md from it. An item in the spec's Removed list that a user could observe (a bus event, attribute or option) has a row there too. `tests/fixtures/compat_0_8.json` holds what 0.8.0 gave each frozen entity key, its English name included; a row changes only with a row in that table.
- **A change is done when** the gate passes: `script/gate.sh` (ruff, ruff format, `mypy --strict`, pytest at coverage in total and per module), plus hassfest (`script/hassfest.sh`) and the Marketplace's repository validation (`hacs/action`). CI runs all of them, and the weekly canary (`ha-beta-canary.yml`) runs all of them against the newest HA release, betas included.
- **Library APIs are checked, not recalled.** Every aiokwikset or HA name a change relies on (a call, a model field, a method such as `from_api`) exists in the pinned, installed package. That includes names in docs, specs and plans. Review checks each one against the installed source.
