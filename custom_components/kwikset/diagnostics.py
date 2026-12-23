"""Diagnostics for a config entry: the entry and what the cloud reported, redacted."""

from collections.abc import Mapping
from typing import Any, Final

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_EMAIL
from homeassistant.core import HomeAssistant

from .const import CONF_HOME_ID, CONF_TOKENS
from .coordinator import KwiksetConfigEntry

# Entry keys, and the cloud's keys in the models' raw payloads, that identify someone:
# tokens, email addresses, names, phone numbers, serial numbers and IDs
TO_REDACT: Final = frozenset(
    {
        CONF_EMAIL,
        CONF_HOME_ID,
        CONF_TOKENS,
        "alloweddevices",
        "deviceid",
        "email",
        "firstname",
        "homeid",
        "lastname",
        "owneremail",
        "phonenumber",
        "provisioninginfo",
        "serialnumber",
        "sharedbyname",
        "sharedwithname",
        "subjectmatter",
        "user",
    }
)


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: KwiksetConfigEntry
) -> dict[str, Any]:
    """Return the entry, the signed-in user and the Home's data, redacted.

    Each model is dumped as the payload the cloud sent (its ``raw``), so the payloads
    show the last poll: live updates change only the parsed fields. ``Any``: the
    payloads are whatever JSON the cloud sent.
    """
    runtime = entry.runtime_data
    coordinator = runtime.coordinator
    data = coordinator.data

    def raw(payload: Mapping[str, Any]) -> dict[str, Any]:
        return async_redact_data(payload, TO_REDACT)

    return {
        "entry": {
            "title": entry.title,
            "version": entry.version,
            "minor_version": entry.minor_version,
            "data": async_redact_data(entry.data, TO_REDACT),
            "options": dict(entry.options),
        },
        "user": raw(runtime.user.raw),
        "last_update_success": coordinator.last_update_success,
        # A list, not a mapping by device ID, so the IDs stay redacted
        "locks": [
            {
                "device": raw(lock.device.raw),
                "details": raw(lock.details.raw),
                "history": raw(lock.history.raw) if lock.history else None,
            }
            for lock in data.locks.values()
        ],
        "shared_users": (
            [raw(user.raw) for user in data.shared_users]
            if data.shared_users is not None
            else None
        ),
    }
