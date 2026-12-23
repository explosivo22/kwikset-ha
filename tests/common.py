"""Helpers that turn the vendored aiokwikset wire fixtures into real models."""

from collections.abc import Mapping
from dataclasses import dataclass, fields
import json
import logging
from pathlib import Path
from typing import Any, Protocol, Self, override
from unittest.mock import AsyncMock

from aiokwikset import (
    ConnectionState,
    DeviceEvent,
    HistoryPage,
    HomeEvent,
    MFAChallenge,
    SubscriptionError,
    TokenSet,
)
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.core import HomeAssistant

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "aiokwikset"

# The Home that users_me_homes.json lists first and homes_v2_devices.json describes
MOCK_HOME_ID = "home-0001"
MOCK_HOME_NAME = "Home 1"
# The account in users_me.json
MOCK_EMAIL = "user1@example.com"
# The Lock that homes_v2_devices.json lists, and devices_v2.json describes
MOCK_DEVICE_ID = "device-0001"
# The Home's Shared user count (key home_user_count)
SHARED_USERS = "sensor.home_1_shared_users"

MOCK_TOKENS = TokenSet(
    email=MOCK_EMAIL,
    id_token="mock-id-token",
    access_token="mock-access-token",
    refresh_token="mock-refresh-token",
)

# A pending MFA challenge as the broker opens one: a code went out by email
MOCK_CHALLENGE = MFAChallenge(
    session="mock-session",
    username=MOCK_EMAIL,
    mediums=("phone", "email"),
    medium="email",
    _password="test-password",
)


class ApiModel(Protocol):
    """An aiokwikset model built from one cloud payload."""

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> Self:
        """Parse the payload."""
        ...


def load_body(name: str) -> Any:
    """Return the response body a wire fixture recorded.

    ``Any`` because the body is whatever JSON the cloud sent.
    """
    envelope = json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))
    if not envelope["ok"]:
        msg = f"{name} records a failed request, which has no body to parse"
        raise ValueError(msg)
    return envelope["body"]


def load_model[M: ApiModel](model: type[M], name: str) -> M:
    """Parse a fixture's whole body as ``model``, as the library does for it.

    Use it for the endpoints the library reads whole: ``homes_v2`` (``HomeDevices``),
    history (``HistoryPage``) and access-code status (``AccessCodeStatus``).
    """
    return model.from_api(load_body(name))


def load_models[M: ApiModel](model: type[M], name: str) -> list[M]:
    """Parse each item of a fixture's ``{"data": [...]}`` envelope as ``model``.

    Single-object endpoints (``users/me``, ``devices_v2``) are enveloped too; their
    model is the first item.
    """
    return [model.from_api(item) for item in load_body(name)["data"]]


USAGE_REPORT = "Detected that custom integration 'kwikset'"
# The logger HA reports a config entry that failed to set up or migrate on
CONFIG_ENTRIES_LOGGER = "homeassistant.config_entries"


class UsageReports(logging.Handler):
    """Collects Home Assistant's usage reports about this integration."""

    def __init__(self) -> None:
        """Start with no reports."""
        super().__init__(logging.DEBUG)
        self.messages: list[str] = []

    @override
    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        if message.startswith(USAGE_REPORT):
            self.messages.append(message)


class ErrorLogs(logging.Handler):
    """Collects the error-level records of the loggers it is attached to."""

    def __init__(self) -> None:
        """Start with no records."""
        super().__init__(logging.ERROR)
        self.messages: list[str] = []

    @override
    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def wire_keys(model: type[DeviceEvent | HomeEvent]) -> frozenset[str]:
    """Return the wire keys a live-update model parses, from its fields' aliases."""
    return frozenset(
        alias for field in fields(model) if (alias := field.metadata.get("alias"))
    )


def _checked_wire[W: Mapping[str, Any]](
    model: type[DeviceEvent | HomeEvent], wire: W
) -> W:
    """Return ``wire`` if the model parses every key, else fail the test.

    ``from_api`` keeps an unknown key in ``raw`` only, so a misspelt key (``lockstatus``
    for ``devicestatus``) would build an update that changes nothing.
    """
    if unknown := sorted(wire.keys() - wire_keys(model)):
        msg = f"{model.__name__} parses no wire key {unknown}"
        raise ValueError(msg)
    return wire


def device_event(device_id: str = MOCK_DEVICE_ID, **wire: Any) -> DeviceEvent:
    """Return a live update for a Lock, built from ``onManageDevice`` wire keys.

    ``Any``: the keys carry whatever JSON the cloud sends.
    """
    return DeviceEvent.from_api(
        {"email": MOCK_EMAIL, "deviceid": device_id, **_checked_wire(DeviceEvent, wire)}
    )


def recorded_home_event(operation: str, **wire: Any) -> HomeEvent:
    """Return the Home live update a real account got for ``operation``, as recorded.

    ``tests/fixtures/live_sharing_events.json`` holds ``ShareHome`` (an invite) and
    ``DeleteShare`` (a removal) for ``MOCK_HOME_ID``. ``wire`` replaces keys of the
    update, as wire keys (``homeid``); ``Any``: they carry whatever JSON the cloud sends.
    """
    updates = json.loads(
        (FIXTURES_DIR.parent / "live_sharing_events.json").read_text(encoding="utf-8")
    )["updates"]
    update = next(
        item["update"]
        for item in updates
        if item["update"]["operationtype"] == operation
    )
    return HomeEvent.from_api({**update, **_checked_wire(HomeEvent, wire)})


def recorded_history() -> HistoryPage:
    """Return the history page a real Lock gave, trimmed to one event of each kind.

    ``tests/fixtures/live_lock_history.json`` is the output of
    ``script/capture_lock_history.py``, since removed (spec open item 3): 12 of the
    Lock's 200 latest events, one of each kind, with the pair the cloud listed out of
    order last (an unlock, then the lock one second after it).
    """
    pages = json.loads(
        (FIXTURES_DIR.parent / "live_lock_history.json").read_text(encoding="utf-8")
    )
    return HistoryPage.from_api(pages[0]["page"])


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveUpdates:
    """Drives the callbacks the integration gave the mocked subscription manager."""

    client: AsyncMock

    def push(self, event: DeviceEvent) -> None:
        """Deliver a live update, as the library does on the event loop."""
        self.client.subscriptions.subscribe_device.call_args.args[0](event)

    def push_home(self, event: HomeEvent) -> None:
        """Deliver a live update for a Home or its sharing."""
        self.client.subscriptions.subscribe_home.call_args.args[0](event)

    def set_state(self, state: ConnectionState) -> None:
        """Report a new connection state to the state listener."""
        self.client.subscriptions.add_state_listener.call_args.args[0](state)

    def fail(self, err: SubscriptionError) -> None:
        """Report an error for the device subscription."""
        self.client.subscriptions.subscribe_device.call_args.kwargs["on_error"](err)


def reauth_flows(hass: HomeAssistant, entry: MockConfigEntry) -> int:
    """Return how many reauth flows are open for ``entry``."""
    return sum(
        1
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == SOURCE_REAUTH
        and flow["context"].get("entry_id") == entry.entry_id
    )


def shared_users(hass: HomeAssistant) -> str:
    """Return the Shared user count's state."""
    state = hass.states.get(SHARED_USERS)
    assert state is not None
    return state.state
