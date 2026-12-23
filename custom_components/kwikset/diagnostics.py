"""Diagnostics for a config entry: the entry and what the cloud reported, redacted."""

from collections.abc import Mapping
from typing import Any, Final

from homeassistant.components.diagnostics import REDACTED, async_redact_data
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

# An Access code record's PIN, name and the cloud's token for its create
RECORD_TO_REDACT: Final = frozenset({"code", "name", "sync_token"})


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: KwiksetConfigEntry
) -> dict[str, Any]:
    """Return the entry, the signed-in user, the Home's data and its records, redacted.

    Each model is dumped as the payload the cloud sent (its ``raw``), so the payloads
    show the last poll: live updates change only the parsed fields. ``Any``: the
    payloads are whatever JSON the cloud sent.
    """
    runtime = entry.runtime_data
    coordinator = runtime.coordinator
    data = coordinator.data

    def redacted(payload: Mapping[str, Any]) -> dict[str, Any]:
        return async_redact_data(payload, TO_REDACT)

    return {
        "entry": {
            # The Home's name, which is often the family's
            "title": REDACTED,
            "version": entry.version,
            "minor_version": entry.minor_version,
            "data": async_redact_data(entry.data, TO_REDACT),
            "options": dict(entry.options),
        },
        "user": redacted(runtime.user.raw),
        "last_update_success": coordinator.last_update_success,
        # Whether live updates are flowing, or the poll is standing in for them
        "live_updates": str(runtime.client.subscriptions.state),
        # A list, not a mapping by device ID, so the IDs stay redacted
        "locks": [
            {
                "device": redacted(lock.device.raw),
                "details": redacted(lock.details.raw) if lock.details else None,
                "history": redacted(lock.history.raw) if lock.history else None,
                "access_codes": [
                    async_redact_data(record.as_dict(), RECORD_TO_REDACT)
                    for record in lock.access_codes.values()
                ],
            }
            for lock in data.locks.values()
        ],
        "shared_users": (
            [redacted(user.raw) for user in data.shared_users]
            if data.shared_users is not None
            else None
        ),
    }
