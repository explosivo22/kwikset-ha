"""Shared fixtures for the Kwikset tests.

The library boundary is mocked and nothing below it (CODING_STANDARDS.md §13):
``KwiksetAuth`` and ``KwiksetClient`` are ``AsyncMock``s specced on the real classes,
returning real aiokwikset models parsed from the vendored wire fixtures.
"""

from collections.abc import Generator
from dataclasses import dataclass
import logging
from unittest.mock import AsyncMock, MagicMock, patch

from aiokwikset import (
    AccessCodesApi,
    CommandsApi,
    ConnectionState,
    DeviceDetails,
    DevicesApi,
    HistoryApi,
    HistoryPage,
    Home,
    HomeDevices,
    HomesApi,
    KwiksetAuth,
    KwiksetClient,
    SharedUser,
    SubscriptionManager,
    User,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.kwikset.config_flow import KwiksetConfigFlow
from custom_components.kwikset.const import CONF_HOME_ID, CONF_TOKENS, DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_EMAIL
from homeassistant.core import HomeAssistant

from .common import (
    CONFIG_ENTRIES_LOGGER,
    MOCK_EMAIL,
    MOCK_HOME_ID,
    MOCK_HOME_NAME,
    MOCK_TOKENS,
    ErrorLogs,
    LiveUpdates,
    UsageReports,
    load_model,
    load_models,
)


@pytest.fixture(autouse=True)
def fail_on_usage_report() -> Generator[None]:
    """Fail any test in which Home Assistant reports this integration's API usage.

    HA logs such a report when the integration uses a deprecated or wrong API
    (``homeassistant.helpers.frame.report_usage``). It is a warning at runtime, so
    without this a deprecation could pass every test (CODING_STANDARDS.md §13).
    """
    handler = UsageReports()
    frame_logger = logging.getLogger("homeassistant.helpers.frame")
    frame_logger.addHandler(handler)
    try:
        yield
    finally:
        frame_logger.removeHandler(handler)
    if handler.messages:
        pytest.fail(
            "Home Assistant reported the integration's API usage:\n"
            + "\n".join(handler.messages)
        )


@pytest.fixture(autouse=True)
def fail_on_setup_error(request: pytest.FixtureRequest) -> Generator[None]:
    """Fail any test in which a config entry fails to set up or migrate, unexpectedly.

    HA logs the failure and carries on, so a test that creates an entry passes even
    when setting the entry up fails, such as a flow test that leaves the library
    unpatched and reaches the real cloud. Mark a test ``expect_setup_error`` when the
    failure is what it checks.
    """
    handler = ErrorLogs()
    config_entries_logger = logging.getLogger(CONFIG_ENTRIES_LOGGER)
    config_entries_logger.addHandler(handler)
    try:
        yield
    finally:
        config_entries_logger.removeHandler(handler)
    if handler.messages and not request.node.get_closest_marker("expect_setup_error"):
        pytest.fail(
            "A config entry failed to set up or migrate:\n"
            + "\n".join(handler.messages)
        )


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a current (VERSION 7) config entry for the fixtures' Home."""
    return MockConfigEntry(
        domain=DOMAIN,
        version=KwiksetConfigFlow.VERSION,
        minor_version=KwiksetConfigFlow.MINOR_VERSION,
        unique_id=MOCK_HOME_ID,
        title=MOCK_HOME_NAME,
        data={
            CONF_EMAIL: MOCK_EMAIL,
            CONF_HOME_ID: MOCK_HOME_ID,
            CONF_TOKENS: MOCK_TOKENS.to_dict(),
        },
    )


@pytest.fixture
def mock_auth() -> AsyncMock:
    """Return a signed-in ``KwiksetAuth`` holding ``MOCK_TOKENS``.

    Patch it in where the integration imports ``KwiksetAuth`` from.
    """
    auth = AsyncMock(spec=KwiksetAuth)
    auth.tokens = MOCK_TOKENS
    auth.login.return_value = MOCK_TOKENS
    auth.verify_mfa.return_value = MOCK_TOKENS
    auth.refresh.return_value = MOCK_TOKENS
    auth.get_id_token.return_value = MOCK_TOKENS.id_token
    return auth


@pytest.fixture
def mock_client() -> AsyncMock:
    """Return a ``KwiksetClient`` whose reads answer from the wire fixtures.

    Its namespaces are instance attributes, which ``spec=KwiksetClient`` can't see,
    so each is its own mock specced on its class. Patch it in where the integration
    imports ``KwiksetClient`` from.
    """
    client = AsyncMock(spec=KwiksetClient)

    client.homes = AsyncMock(spec=HomesApi)
    client.homes.get_user.return_value = load_models(User, "users_me.json")[0]
    client.homes.list.return_value = load_models(Home, "users_me_homes.json")
    client.homes.get_devices.return_value = load_model(
        HomeDevices, "homes_v2_devices.json"
    )
    client.homes.list_shared_users.return_value = load_models(
        SharedUser, "homes_sharedusers.json"
    )

    client.devices = AsyncMock(spec=DevicesApi)
    client.devices.get.return_value = load_models(DeviceDetails, "devices_v2.json")[0]

    client.history = AsyncMock(spec=HistoryApi)
    client.history.get.return_value = load_model(HistoryPage, "history_v4.json")

    client.commands = AsyncMock(spec=CommandsApi)
    client.access_codes = AsyncMock(spec=AccessCodesApi)
    client.subscriptions = AsyncMock(spec=SubscriptionManager)
    client.subscriptions.state = ConnectionState.CONNECTED
    # The handles that stop each subscription
    client.subscriptions.subscribe_device.return_value = AsyncMock()
    client.subscriptions.subscribe_home.return_value = AsyncMock()
    return client


@dataclass(frozen=True, slots=True, kw_only=True)
class PatchedLibrary:
    """The patched aiokwikset classes, so a test can read what they were built with."""

    auth_class: MagicMock
    client_class: MagicMock


@pytest.fixture
def mock_flow_library(
    mock_auth: AsyncMock, mock_client: AsyncMock
) -> Generator[PatchedLibrary]:
    """Make the config flow build ``mock_auth`` and ``mock_client``.

    Yields the patched classes, so a test can read the arguments they were built with.
    """
    with (
        patch(
            "custom_components.kwikset.config_flow.KwiksetAuth", return_value=mock_auth
        ) as auth_class,
        patch(
            "custom_components.kwikset.config_flow.KwiksetClient",
            return_value=mock_client,
        ) as client_class,
    ):
        yield PatchedLibrary(auth_class=auth_class, client_class=client_class)


@pytest.fixture
def mock_setup_library(
    mock_auth: AsyncMock, mock_client: AsyncMock
) -> Generator[PatchedLibrary]:
    """Make ``async_setup_entry`` build ``mock_auth`` and ``mock_client``.

    Yields the patched classes, so a test can read the arguments they were built with
    (``on_tokens`` among them).
    """
    with (
        patch(
            "custom_components.kwikset.KwiksetAuth", return_value=mock_auth
        ) as auth_class,
        patch(
            "custom_components.kwikset.KwiksetClient", return_value=mock_client
        ) as client_class,
    ):
        yield PatchedLibrary(auth_class=auth_class, client_class=client_class)


@pytest.fixture
async def init_integration(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_setup_library: PatchedLibrary,
    freezer: FrozenDateTimeFactory,
) -> MockConfigEntry:
    """Set up ``mock_config_entry`` on the mocked library, and return it loaded.

    It takes ``freezer`` so the clock is frozen before setup: a timer scheduled on
    the real clock reads as overdue once a test freezes it, and fires at once.
    """
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED
    return mock_config_entry


@pytest.fixture
def live_updates(mock_client: AsyncMock) -> LiveUpdates:
    """Return the driver for the live-update callbacks the integration registered."""
    return LiveUpdates(client=mock_client)
