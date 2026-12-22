"""Helpers that turn the vendored aiokwikset wire fixtures into real models."""

from collections.abc import Mapping
import json
import logging
from pathlib import Path
from typing import Any, Protocol, Self, override

from aiokwikset import MFAChallenge, TokenSet

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "aiokwikset"

# The Home that users_me_homes.json lists first and homes_v2_devices.json describes
MOCK_HOME_ID = "home-0001"
MOCK_HOME_NAME = "Home 1"
# The account in users_me.json
MOCK_EMAIL = "user1@example.com"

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
