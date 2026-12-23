"""The lock entity of each Lock."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, Final, override

from aiokwikset import LockStatus

from homeassistant.components.lock import LockEntity
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later

from .coordinator import KwiksetConfigEntry, KwiksetCoordinator, KwiksetLockData
from .entity import KwiksetEntity, async_add_lock_entities

# Commands go to one cloud, one at a time
PARALLEL_UPDATES = 1

# Seconds to wait for a live update to confirm a command before reading the Home again
CONFIRM_TIMEOUT: Final = 30


async def async_setup_entry(
    hass: HomeAssistant,
    entry: KwiksetConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the lock entity of each Lock, now and as Locks join the Home."""
    coordinator = entry.runtime_data.coordinator
    async_add_lock_entities(
        entry,
        async_add_entities,
        lambda device_id: [KwiksetLock(coordinator, device_id)],
    )


class KwiksetLock(KwiksetEntity, LockEntity):
    """Locks and unlocks a Lock, and shows its Lock status.

    After a command the entity shows the Lock status it asked for straight away. A live
    update with that Lock status confirms it; until one does, other updates (and a
    stale Lock status) leave it showing, except a jam. With no confirmation within
    CONFIRM_TIMEOUT the coordinator reads the Home once, and what that reports shows.
    """

    # The Lock's main entity takes the device's name
    _attr_name = None
    _attr_translation_key = "lock"

    def __init__(self, coordinator: KwiksetCoordinator, device_id: str) -> None:
        """Create the lock entity of the Lock ``device_id``."""
        self._expected: LockStatus | None = None
        self._cancel_confirm: CALLBACK_TYPE | None = None
        # The read that follows an unconfirmed command, while it runs
        self._confirm_read: asyncio.Task[None] | None = None
        super().__init__(coordinator, device_id, "lock")

    @callback
    @override
    def _async_update_attrs(self, lock: KwiksetLockData) -> None:
        lock_status = lock.device.lock_status
        if self._expected is not None:
            if (
                lock_status is not self._expected
                and lock_status is not LockStatus.JAMMED
            ):
                return
            self._async_stop_waiting()
        self._async_show(lock_status)

    @callback
    def _async_show(self, lock_status: LockStatus | None) -> None:
        """Show a Lock status; unknown and missing leave the state unknown."""
        self._attr_is_locked = (
            None
            if lock_status is None or lock_status is LockStatus.UNKNOWN
            else lock_status is LockStatus.LOCKED
        )
        self._attr_is_jammed = lock_status is LockStatus.JAMMED

    @override
    async def async_lock(self, **kwargs: Any) -> None:
        """Lock the Lock."""
        await self._async_command(
            self.coordinator.client.commands.lock, LockStatus.LOCKED
        )

    @override
    async def async_unlock(self, **kwargs: Any) -> None:
        """Unlock the Lock."""
        await self._async_command(
            self.coordinator.client.commands.unlock, LockStatus.UNLOCKED
        )

    async def _async_command(
        self, command: Callable[[str], Awaitable[None]], expected: LockStatus
    ) -> None:
        """Send ``command``, then show ``expected`` until a live update confirms it."""
        locking = expected is LockStatus.LOCKED
        self._attr_is_locking = locking
        self._attr_is_unlocking = not locking
        self.async_write_ha_state()
        try:
            await self.async_send_command(command(self.device_id))
        except HomeAssistantError:
            self._attr_is_locking = self._attr_is_unlocking = False
            self.async_write_ha_state()
            raise
        self._attr_is_locking = self._attr_is_unlocking = False
        self._async_stop_waiting()
        lock = self.lock_data
        if lock is not None and lock.device.lock_status is expected:
            # A live update confirmed it while the command was out
            self._async_show(expected)
        else:
            self._expected = expected
            self._async_show(expected)
            self._cancel_confirm = async_call_later(
                self.hass, CONFIRM_TIMEOUT, self._async_confirm_timed_out
            )
        self.async_write_ha_state()

    @callback
    def _async_confirm_timed_out(self, _now: datetime) -> None:
        """Stop waiting, and read the Home again as entry work, which unloading cancels."""
        self._cancel_confirm = None
        self._expected = None
        self._confirm_read = self.coordinator.config_entry.async_create_background_task(
            self.hass, self._async_read_unconfirmed(), "kwikset lock confirmation"
        )

    async def _async_read_unconfirmed(self) -> None:
        """Read the Home; what it reports replaces the expected Lock status."""
        # Not async_request_refresh: its cooldown could skip this one read
        await self.coordinator.async_refresh()
        self._confirm_read = None
        if self._expected is not None:
            # A newer command is waiting for its own confirmation
            return
        # Unchanged data doesn't reach the entity, so show it here
        if (lock := self.lock_data) is not None:
            self._async_show(lock.device.lock_status)
        self.async_write_ha_state()

    @callback
    def _async_stop_waiting(self) -> None:
        """Stop waiting for a command's confirmation."""
        self._expected = None
        if self._cancel_confirm is not None:
            self._cancel_confirm()
            self._cancel_confirm = None

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Stop waiting for a confirmation that no longer matters."""
        self._async_stop_waiting()
        if self._confirm_read is not None:
            self._confirm_read.cancel()
            self._confirm_read = None
        await super().async_will_remove_from_hass()
