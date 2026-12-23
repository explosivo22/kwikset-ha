"""The upgrade contract: every frozen entity key keeps what 0.8.0 gave it.

``tests/fixtures/compat_0_8.json`` records, per key of the spec's compatibility table,
the unique ID and the registry properties 0.8.0 set. An upgrade in place keeps the
registry entry, so a change here shows up as a changed unit, class or default on
existing installs (and a statistics repair for a changed unit or state class).
"""

import inspect
import json
from pathlib import Path
from typing import Any

import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry, MockUser

from custom_components.kwikset.const import DOMAIN
from homeassistant.components.sensor import ATTR_STATE_CLASS
from homeassistant.core import Context, HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import entity_registry as er

from .common import MOCK_DEVICE_ID, MOCK_HOME_ID

# Any: each row is the JSON the fixture holds
ROWS: list[dict[str, Any]] = json.loads(
    (Path(__file__).parent / "fixtures" / "compat_0_8.json").read_text(encoding="utf-8")
)["entities"]

pytestmark = pytest.mark.usefixtures("mock_setup_library")


@pytest.mark.parametrize("row", ROWS, ids=lambda row: row["key"])
async def test_entity_matches_0_8(
    init_integration: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    row: dict[str, Any],
) -> None:
    """The key has 0.8.0's unique ID, device class, state class, unit, category and default."""
    owner = MOCK_HOME_ID if row["scope"] == "home" else MOCK_DEVICE_ID
    entity_id = entity_registry.async_get_entity_id(
        row["platform"], DOMAIN, f"{owner}_{row['key']}"
    )
    assert entity_id is not None, f"no {row['platform']} with {owner}_{row['key']}"
    entry = entity_registry.async_get(entity_id)
    assert entry is not None

    assert entry.original_device_class == row["device_class"]
    assert (entry.capabilities or {}).get(ATTR_STATE_CLASS) == row["state_class"]
    assert entry.unit_of_measurement == row["unit"]
    assert entry.entity_category == row["entity_category"]
    assert (entry.disabled_by is None) is row["enabled"]


@pytest.mark.parametrize("row", ROWS, ids=lambda row: row["key"])
async def test_entity_keeps_0_8_name(
    init_integration: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    row: dict[str, Any],
) -> None:
    """The key has 0.8.0's English name, or the ``renamed_to`` its Breaking changes row names.

    A renamed entity keeps its ID, but its friendly name changes on every install, so
    a rename is recorded in the fixture, never made unnoticed.
    """
    owner = MOCK_HOME_ID if row["scope"] == "home" else MOCK_DEVICE_ID
    entity_id = entity_registry.async_get_entity_id(
        row["platform"], DOMAIN, f"{owner}_{row['key']}"
    )
    assert entity_id is not None
    entry = entity_registry.async_get(entity_id)
    assert entry is not None

    assert entry.original_name == row.get("renamed_to", row["name"])
    assert row.get("renamed_to", object()) != row["name"]


@pytest.mark.parametrize("row", ROWS, ids=lambda row: row["key"])
def test_unit_is_not_translated(row: dict[str, Any]) -> None:
    """No frozen key takes its unit from the translations.

    A translated unit differs by language, so a non-English install would see the unit
    change on upgrade even where the English one matches 0.8.0.
    """
    strings = json.loads(
        (
            Path(__file__).parent.parent
            / "custom_components"
            / "kwikset"
            / "strings.json"
        ).read_text(encoding="utf-8")
    )
    entity = strings["entity"].get(row["platform"], {}).get(row["key"], {})
    assert "unit_of_measurement" not in entity


def test_every_frozen_key_is_recorded() -> None:
    """The fixture holds each entity key the spec's compatibility table freezes."""
    spec = (
        Path(__file__).parent.parent / "docs" / "specs" / "0.9.0-rewrite.md"
    ).read_text(encoding="utf-8")
    line = next(row for row in spec.splitlines() if row.startswith("| Entity keys |"))
    frozen = {part.strip(" `") for part in line.split("|")[2].split(",")}
    assert {row["key"] for row in ROWS} == frozen


# Any: each action's fields are the JSON the fixture holds
ACTIONS: dict[str, dict[str, dict[str, Any]]] = json.loads(
    (Path(__file__).parent / "fixtures" / "compat_0_8.json").read_text(encoding="utf-8")
)["actions"]

# Actions a later slice of the plan rebuilds; each leaves this set when it lands
PENDING_ACTIONS: frozenset[str] = frozenset()

# What 0.8.0 took that 0.9.0 refuses, as (action, field or None, value) → the start of
# the spec's Breaking changes row that records it. (action, None, None) is an action
# removed; (action, None, "admin") one that now needs an admin user.
ACCEPTED_BREAKS: dict[tuple[str, str | None, Any], str] = {
    (
        "delete_all_access_codes",
        None,
        None,
    ): "`kwikset.delete_all_access_codes` removed",
    ("create_access_code", "slot", 255): "Slots are 1–250",
    **{
        (action, None, "admin"): "The access-code actions that change a Lock"
        for action in (
            "create_access_code",
            "edit_access_code",
            "enable_access_code",
            "disable_access_code",
            "delete_access_code",
        )
    },
    **{
        (action, None, "admin"): (
            "`invite_user`, `update_user` and `delete_user` need an admin user"
        )
        for action in ("invite_user", "update_user", "delete_user")
    },
    ("set_autolock", None, "admin"): "`set_autolock` needs an admin user",
    **{
        (action, "slot", slot): "Slots are 1–250"
        for action in (
            "edit_access_code",
            "enable_access_code",
            "disable_access_code",
            "delete_access_code",
        )
        for slot in (0, 255)
    },
}


def _breaking_rows() -> list[str]:
    """Return the first cell of every row of the spec's Breaking changes table."""
    spec = (
        Path(__file__).parent.parent / "docs" / "specs" / "0.9.0-rewrite.md"
    ).read_text(encoding="utf-8")
    section = spec.split("## Breaking changes", 1)[1].split("\n## ", 1)[0]
    return [
        line.split("|")[1].strip()
        for line in section.splitlines()
        if line.startswith("| ") and not line.startswith("| Change |")
    ]


def _accepted(action: str, field: str | None, value: Any) -> bool:
    """Return whether a refusal is listed, failing if its Breaking changes row is gone."""
    row = ACCEPTED_BREAKS.get((action, field, value))
    if row is None:
        return False
    assert any(cell.startswith(row) for cell in _breaking_rows()), (
        f"no Breaking changes row starts {row!r}"
    )
    return True


def _values(field: dict[str, Any]) -> list[Any]:
    """Return the values 0.8.0's field offered: its ends, options, example and default."""
    values: list[Any] = []
    if field["selector"] == "number":
        values += [field["min"], field["max"]]
    if field["selector"] == "select":
        options = field["options"]
        values += [[option] for option in options] if field["multiple"] else options
    values += [field[name] for name in ("example", "default") if name in field]
    return values


@pytest.mark.parametrize(
    "action", sorted(set(ACTIONS) - PENDING_ACTIONS), ids=lambda action: action
)
async def test_action_takes_0_8_fields(
    hass: HomeAssistant, init_integration: MockConfigEntry, action: str
) -> None:
    """Each field 0.8.0's action had still exists, no more strictly, taking its values.

    Anything 0.9.0 refuses that 0.8.0 took is in ACCEPTED_BREAKS, which names its
    Breaking changes row, so a script written for 0.8.0 fails only where the spec says.
    """
    service = hass.services.async_services_for_domain(DOMAIN).get(action)
    if service is None:
        assert _accepted(action, None, None), f"{action} is gone"
        return
    schema = service.schema
    assert isinstance(schema, probatio.Schema)
    keys = {str(key): key for key in schema.schema}

    for name, field in ACTIONS[action].items():
        assert name in keys, f"{action} lost {name}"
        key = keys[name]
        if not field["required"]:
            assert not isinstance(key, probatio.Required), f"{action} requires {name}"
        validator = schema.schema[key]
        for value in _values(field):
            try:
                validator(value)
            except probatio.Invalid:
                assert _accepted(action, name, value), (
                    f"{action} refuses {name}={value!r}"
                )
    added = [
        str(key)
        for key in schema.schema
        if isinstance(key, probatio.Required) and str(key) not in ACTIONS[action]
    ]
    assert not added, f"{action} requires new fields {added}"


ADMIN_ACTIONS_0_8: frozenset[str] = frozenset(
    json.loads(
        (Path(__file__).parent / "fixtures" / "compat_0_8.json").read_text(
            encoding="utf-8"
        )
    )["admin_actions"]
)


async def _needs_admin(hass: HomeAssistant, action: str, user: MockUser) -> bool:
    """Return whether an action refuses a non-admin user before reading its data.

    Its handler is called directly with no data: an admin action raises Unauthorized
    first, and any other fails reading the data it needs.
    """
    service = hass.services.async_services_for_domain(DOMAIN)[action]
    call = ServiceCall(hass, DOMAIN, action, {}, Context(user_id=user.id))
    try:
        result = service.job.target(call)
        if inspect.isawaitable(result):
            await result
    except Unauthorized:
        return True
    except KeyError, HomeAssistantError:
        return False
    return False


@pytest.mark.parametrize(
    "action", sorted(set(ACTIONS) - PENDING_ACTIONS), ids=lambda action: action
)
async def test_action_admin_only_as_in_0_8(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    hass_read_only_user: MockUser,
    action: str,
) -> None:
    """An action 0.8.0 let any user run needs an admin only where the spec says so."""
    if not hass.services.has_service(DOMAIN, action):
        return
    if await _needs_admin(hass, action, hass_read_only_user):
        assert action in ADMIN_ACTIONS_0_8 or _accepted(action, None, "admin"), (
            f"{action} now needs an admin user"
        )


def test_pending_actions_are_not_built_yet() -> None:
    """An action leaves PENDING_ACTIONS when its slice lands, so the check above runs."""
    services_yaml = (
        Path(__file__).parent.parent / "custom_components" / "kwikset" / "services.yaml"
    ).read_text(encoding="utf-8")
    built = {
        line.split(":")[0] for line in services_yaml.splitlines() if line[:1].isalpha()
    }
    assert not built & PENDING_ACTIONS


def test_every_0_8_action_is_recorded() -> None:
    """The fixture holds every action 0.8.0 registered, and the accepted breaks are real."""
    assert len(ACTIONS) == 12
    for action, field, _ in ACCEPTED_BREAKS:
        assert action in ACTIONS
        assert field is None or field in ACTIONS[action]
