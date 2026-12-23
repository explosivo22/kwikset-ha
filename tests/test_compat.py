"""The upgrade contract: every frozen entity key keeps what 0.8.0 gave it.

``tests/fixtures/compat_0_8.json`` records, per key of the spec's compatibility table,
the unique ID and the registry properties 0.8.0 set. An upgrade in place keeps the
registry entry, so a change here shows up as a changed unit, class or default on
existing installs (and a statistics repair for a changed unit or state class).
"""

import json
from pathlib import Path
from typing import Any

import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.kwikset.const import DOMAIN
from homeassistant.components.sensor import ATTR_STATE_CLASS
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
