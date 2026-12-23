"""Setting selects of each Lock: the auto-lock delay and the keypad brightness."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Final, override

from aiokwikset import Brightness, CommandsApi, Device

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN, PICKER_DELAYS
from .coordinator import KwiksetConfigEntry, KwiksetCoordinator, KwiksetLockData
from .entity import KwiksetEntity, async_add_lock_entities

# Commands go to one cloud, one at a time
PARALLEL_UPDATES = 1

# The brightness levels a Lock takes, by option
_BRIGHTNESS: Final = {
    level.name.lower(): level for level in Brightness if level is not Brightness.UNKNOWN
}


@dataclass(frozen=True, kw_only=True)
class KwiksetSelectEntityDescription(SelectEntityDescription):
    """Describes a setting select of a Lock."""

    value_fn: Callable[[Device], str | None]
    set_fn: Callable[[CommandsApi, Device, str], Awaitable[None]]
    apply_fn: Callable[[Device, str], Device]
    """Return the device as the command leaves it, to show until the Lock reports."""


def _delay_option(device: Device) -> str | None:
    """Return the Lock's auto-lock delay as an option, or None if the picker lacks it.

    The cloud reports 0 while auto-lock is off, and a Lock set over BLE may hold a
    delay the picker doesn't offer.
    """
    if device.autolock_delay in PICKER_DELAYS:
        return str(device.autolock_delay)
    return None


def _set_delay(commands: CommandsApi, device: Device, option: str) -> Awaitable[None]:
    """Send a delay with auto-lock as it is: while off, it stores the delay only.

    Refused while the cloud leaves auto-lock's state out: sending it as off could turn
    off an auto-lock that is on.
    """
    if device.autolock_enabled is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="autolock_state_unknown"
        )
    return commands.set_autolock(
        device.device_id, device.autolock_enabled is True, int(option)
    )


def _brightness_option(device: Device) -> str | None:
    """Return the keypad brightness as an option, or None if the Lock didn't say."""
    level = device.brightness
    if level is None or level is Brightness.UNKNOWN:
        return None
    return level.name.lower()


SELECTS: Final = (
    KwiksetSelectEntityDescription(
        key="autolock_delay",
        translation_key="autolock_delay",
        entity_category=EntityCategory.CONFIG,
        options=[str(delay) for delay in PICKER_DELAYS],
        value_fn=_delay_option,
        set_fn=_set_delay,
        apply_fn=lambda device, option: replace(device, autolock_delay=int(option)),
    ),
    KwiksetSelectEntityDescription(
        key="keypad_brightness",
        translation_key="keypad_brightness",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        options=list(_BRIGHTNESS),
        value_fn=_brightness_option,
        set_fn=lambda commands, device, option: commands.set_brightness(
            device.device_id, _BRIGHTNESS[option]
        ),
        apply_fn=lambda device, option: replace(device, brightness=_BRIGHTNESS[option]),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: KwiksetConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add each Lock's setting selects, now and as Locks join the Home."""
    coordinator = entry.runtime_data.coordinator
    async_add_lock_entities(
        entry,
        async_add_entities,
        lambda device_id: [
            KwiksetSelect(coordinator, device_id, description)
            for description in SELECTS
        ],
    )


class KwiksetSelect(KwiksetEntity, SelectEntity):
    """Chooses one setting of a Lock.

    A value the cloud leaves out, or one the options lack, reads as unknown. After a
    command the select shows the new setting until the Lock reports one.
    """

    entity_description: KwiksetSelectEntityDescription

    def __init__(
        self,
        coordinator: KwiksetCoordinator,
        device_id: str,
        description: KwiksetSelectEntityDescription,
    ) -> None:
        """Create the select ``description`` names for the Lock ``device_id``."""
        self.entity_description = description
        super().__init__(coordinator, device_id, description.key)

    @callback
    @override
    def _async_update_attrs(self, lock: KwiksetLockData) -> None:
        self._attr_current_option = self.entity_description.value_fn(lock.device)

    @override
    async def async_select_option(self, option: str) -> None:
        """Send the chosen setting to the Lock, then show it."""
        description = self.entity_description
        commands = self.coordinator.client.commands
        # Available, so the Home lists the Lock
        device = self.coordinator.data.locks[self.device_id].device
        await self.async_send_command(
            lambda _device_id: description.set_fn(commands, device, option)
        )
        self.coordinator.async_apply_command(
            device, description.apply_fn(device, option)
        )
