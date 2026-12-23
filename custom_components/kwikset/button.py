"""The Refresh lock status button of each Lock."""

from typing import Final, override

from aiokwikset.const import PROOF_OF_STATUS_INTERVAL

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import KwiksetConfigEntry, KwiksetCoordinator
from .entity import KwiksetEntity, async_add_lock_entities

# Commands go to one cloud, one at a time
PARALLEL_UPDATES = 1

# One button per Lock, so one description; kept in a tuple as the other platforms' are
BUTTONS: Final = (
    ButtonEntityDescription(
        key="refresh_lock_status",
        translation_key="refresh_lock_status",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: KwiksetConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add each Lock's refresh button, now and as Locks join the Home."""
    coordinator = entry.runtime_data.coordinator
    async_add_lock_entities(
        entry,
        async_add_entities,
        lambda device_id: [
            KwiksetRefreshButton(coordinator, device_id, description)
            for description in BUTTONS
        ],
    )


class KwiksetRefreshButton(KwiksetEntity, ButtonEntity):
    """Asks a Lock to report its Lock status again, without moving the bolt.

    The Lock answers with a live update. The library sends at most one request per
    Lock in each 15 minutes, as the app does; a press inside them sends nothing.
    """

    def __init__(
        self,
        coordinator: KwiksetCoordinator,
        device_id: str,
        description: ButtonEntityDescription,
    ) -> None:
        """Create the refresh button of the Lock ``device_id``."""
        self.entity_description = description
        super().__init__(coordinator, device_id, description.key)

    @override
    async def async_press(self) -> None:
        """Send the request, or say why the library skipped it."""
        sent = await self.async_send_command(
            self.coordinator.client.commands.request_proof_of_status(self.device_id)
        )
        if not sent:
            # Not a failure: the library sent nothing, and a later press will
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="lock_status_refresh_skipped",
                translation_placeholders={
                    "minutes": str(int(PROOF_OF_STATUS_INTERVAL // 60))
                },
            )
