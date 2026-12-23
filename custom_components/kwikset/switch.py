"""Setting switches of each Lock."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any, Final, override

from aiokwikset import AutoLockDelay, CommandsApi, Device

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import PICKER_DELAYS
from .coordinator import KwiksetConfigEntry, KwiksetCoordinator, KwiksetLockData
from .entity import KwiksetEntity, async_add_lock_entities

# Commands go to one cloud, one at a time
PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class KwiksetSwitchEntityDescription(SwitchEntityDescription):
    """Describes a setting switch of a Lock."""

    value_fn: Callable[[Device], bool | None]
    set_fn: Callable[[CommandsApi, Device, bool], Awaitable[None]]
    apply_fn: Callable[[Device, bool], Device]
    """Return the device as the command leaves it, to show until the Lock reports."""


def _autolock_delay(device: Device, on: bool) -> int | None:
    """Return the delay to send with the auto-lock switch, keeping the Lock's as the app does.

    A delay the picker doesn't offer (one set over BLE, or the 0 the cloud reports while
    auto-lock is off) can't turn it on, so the library's default of 30 s does.
    """
    if on and device.autolock_delay not in PICKER_DELAYS:
        return int(AutoLockDelay.S30)
    return device.autolock_delay


def _set_autolock(commands: CommandsApi, device: Device, on: bool) -> Awaitable[None]:
    """Turn auto-lock on or off with the delay ``_autolock_delay`` picks."""
    return commands.set_autolock(device.device_id, on, _autolock_delay(device, on))


def _apply_autolock(device: Device, on: bool) -> Device:
    """Return the device as turning auto-lock on or off leaves it, delay included."""
    return replace(
        device, autolock_enabled=on, autolock_delay=_autolock_delay(device, on)
    )


SWITCHES: Final = (
    KwiksetSwitchEntityDescription(
        key="led_switch",
        translation_key="led_switch",
        entity_category=EntityCategory.CONFIG,
        value_fn=lambda device: device.led_enabled,
        set_fn=lambda commands, device, on: commands.set_led(device.device_id, on),
        apply_fn=lambda device, on: replace(device, led_enabled=on),
    ),
    KwiksetSwitchEntityDescription(
        key="audio_switch",
        translation_key="audio_switch",
        entity_category=EntityCategory.CONFIG,
        value_fn=lambda device: device.audio_enabled,
        set_fn=lambda commands, device, on: commands.set_audio(device.device_id, on),
        apply_fn=lambda device, on: replace(device, audio_enabled=on),
    ),
    KwiksetSwitchEntityDescription(
        key="secure_screen_switch",
        translation_key="secure_screen_switch",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        value_fn=lambda device: device.secure_screen_enabled,
        set_fn=lambda commands, device, on: commands.set_secure_screen(
            device.device_id, on
        ),
        apply_fn=lambda device, on: replace(device, secure_screen_enabled=on),
    ),
    KwiksetSwitchEntityDescription(
        key="autolock_switch",
        translation_key="autolock_switch",
        entity_category=EntityCategory.CONFIG,
        value_fn=lambda device: device.autolock_enabled,
        set_fn=_set_autolock,
        apply_fn=_apply_autolock,
    ),
    KwiksetSwitchEntityDescription(
        key="secure_mode_switch",
        translation_key="secure_mode_switch",
        entity_category=EntityCategory.CONFIG,
        value_fn=lambda device: device.secure_mode_enabled,
        set_fn=lambda commands, device, on: commands.set_secure_mode(
            device.device_id, on
        ),
        apply_fn=lambda device, on: replace(device, secure_mode_enabled=on),
    ),
    KwiksetSwitchEntityDescription(
        key="double_tap_switch",
        translation_key="double_tap_switch",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        value_fn=lambda device: device.double_tap_enabled,
        set_fn=lambda commands, device, on: commands.set_double_tap(
            device.device_id, on
        ),
        apply_fn=lambda device, on: replace(device, double_tap_enabled=on),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: KwiksetConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add each Lock's setting switches, now and as Locks join the Home."""
    coordinator = entry.runtime_data.coordinator
    async_add_lock_entities(
        entry,
        async_add_entities,
        lambda device_id: [
            KwiksetSwitch(coordinator, device_id, description)
            for description in SWITCHES
        ],
    )


class KwiksetSwitch(KwiksetEntity, SwitchEntity):
    """Turns one setting of a Lock on or off.

    A setting the cloud leaves out reads as off, never as on or unknown. After a
    command the switch shows the new setting until the Lock reports one.
    """

    entity_description: KwiksetSwitchEntityDescription

    def __init__(
        self,
        coordinator: KwiksetCoordinator,
        device_id: str,
        description: KwiksetSwitchEntityDescription,
    ) -> None:
        """Create the switch ``description`` names for the Lock ``device_id``."""
        self.entity_description = description
        super().__init__(coordinator, device_id, description.key)

    @callback
    @override
    def _async_update_attrs(self, lock: KwiksetLockData) -> None:
        self._attr_is_on = self.entity_description.value_fn(lock.device) is True

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the setting on."""
        await self._async_set(True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the setting off."""
        await self._async_set(False)

    async def _async_set(self, on: bool) -> None:
        """Send the setting to the Lock, then show it."""
        description = self.entity_description
        commands = self.coordinator.client.commands
        # Available, so the Home lists the Lock
        device = self.coordinator.data.locks[self.device_id].device
        await self.async_send_command(
            lambda _device_id: description.set_fn(commands, device, on)
        )
        self.coordinator.async_apply_command(device, description.apply_fn(device, on))
