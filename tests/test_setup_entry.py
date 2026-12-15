"""Tests for config entry setup and unload.

Tests the async_setup_entry and async_unload_entry functions including:
- Successful setup with token refresh
- Authentication failure handling
- Connection failure handling
- Device discovery and coordinator creation
- Platform forwarding
- Clean unload and resource cleanup
- Discovery timer cancellation

Quality Scale: Gold tier - complete entry lifecycle testing.
"""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest
from aiokwikset.api import Unauthenticated
from aiokwikset.errors import RequestError
from aiokwikset.errors import TokenExpiredError
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.kwikset import PLATFORMS
from custom_components.kwikset import KwiksetRuntimeData
from custom_components.kwikset import _async_update_devices
from custom_components.kwikset import async_migrate_entry
from custom_components.kwikset import async_setup_entry
from custom_components.kwikset import async_unload_entry
from custom_components.kwikset.const import CONF_ACCESS_TOKEN
from custom_components.kwikset.const import CONF_ACCESS_TOKEN_SECONDARY
from custom_components.kwikset.const import CONF_HOME_ID
from custom_components.kwikset.const import CONF_ID_TOKEN
from custom_components.kwikset.const import CONF_ID_TOKEN_SECONDARY
from custom_components.kwikset.const import CONF_REFRESH_INTERVAL
from custom_components.kwikset.const import CONF_REFRESH_TOKEN
from custom_components.kwikset.const import CONF_REFRESH_TOKEN_SECONDARY
from custom_components.kwikset.const import CONF_STORED_PASSWORD
from custom_components.kwikset.const import DEFAULT_REFRESH_INTERVAL
from custom_components.kwikset.const import DOMAIN

from .conftest import MOCK_ACCESS_TOKEN
from .conftest import MOCK_DEVICE_ID
from .conftest import MOCK_DEVICE_ID_2
from .conftest import MOCK_DEVICE_INFO
from .conftest import MOCK_DEVICE_INFO_2
from .conftest import MOCK_DEVICES
from .conftest import MOCK_EMAIL
from .conftest import MOCK_ENTRY_DATA
from .conftest import MOCK_ENTRY_OPTIONS
from .conftest import MOCK_HOME_ID
from .conftest import MOCK_PASSWORD
from .conftest import MOCK_REFRESH_TOKEN


@pytest.fixture(autouse=True)
def _patch_websocket_setup(request):
    """Patch websocket setup unless the test needs the real implementation.

    The websocket setup is now a background task; patching it avoids
    'coroutine never awaited' warnings from mocked entries.
    Tests marked with ``needs_real_websocket`` get the real function.
    """
    if "needs_real_websocket" in {m.name for m in request.node.iter_markers()}:
        yield
        return
    with patch(
        "custom_components.kwikset._async_setup_websocket",
        new_callable=AsyncMock,
    ):
        yield


# =============================================================================
# Setup Entry Tests
# =============================================================================


class TestAsyncSetupEntry:
    """Tests for async_setup_entry function."""

    async def test_setup_returns_true_on_success(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test setup returns True on successful initialization."""
        entry = MagicMock()
        entry.state = ConfigEntryState.SETUP_IN_PROGRESS
        entry.entry_id = "test_entry_id"
        entry.data = MOCK_ENTRY_DATA.copy()
        entry.options = MOCK_ENTRY_OPTIONS.copy()
        entry.async_on_unload = MagicMock()

        with (
            patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=MagicMock(),
            ),
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ),
        ):
            result = await async_setup_entry(hass, entry)

        assert result is True

    async def test_setup_creates_runtime_data(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test setup creates KwiksetRuntimeData with correct structure."""
        entry = MagicMock()
        entry.state = ConfigEntryState.SETUP_IN_PROGRESS
        entry.entry_id = "test_entry_id"
        entry.data = MOCK_ENTRY_DATA.copy()
        entry.options = MOCK_ENTRY_OPTIONS.copy()
        entry.async_on_unload = MagicMock()

        with (
            patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=MagicMock(),
            ),
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ),
        ):
            await async_setup_entry(hass, entry)

        assert hasattr(entry, "runtime_data")
        assert isinstance(entry.runtime_data, KwiksetRuntimeData)
        assert entry.runtime_data.client is not None
        assert isinstance(entry.runtime_data.devices, dict)
        assert isinstance(entry.runtime_data.known_devices, set)

    async def test_setup_authenticates_with_api(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test setup calls API authentication methods."""
        entry = MagicMock()
        entry.state = ConfigEntryState.SETUP_IN_PROGRESS
        entry.entry_id = "test_entry_id"
        entry.data = MOCK_ENTRY_DATA.copy()
        entry.options = MOCK_ENTRY_OPTIONS.copy()
        entry.async_on_unload = MagicMock()

        with (
            patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=MagicMock(),
            ),
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ),
        ):
            await async_setup_entry(hass, entry)

        # Verify session restoration with tokens
        mock_api.async_authenticate_with_tokens.assert_called_once()
        mock_api.user.get_info.assert_called_once()

    async def test_setup_fetches_devices(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test setup fetches devices from API."""
        entry = MagicMock()
        entry.state = ConfigEntryState.SETUP_IN_PROGRESS
        entry.entry_id = "test_entry_id"
        entry.data = MOCK_ENTRY_DATA.copy()
        entry.options = MOCK_ENTRY_OPTIONS.copy()
        entry.async_on_unload = MagicMock()

        with (
            patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=MagicMock(),
            ),
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ),
        ):
            await async_setup_entry(hass, entry)

        mock_api.device.get_devices.assert_called_once_with(MOCK_HOME_ID)

    async def test_setup_creates_coordinator_for_each_device(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test setup creates a coordinator for each discovered device."""
        entry = MagicMock()
        entry.state = ConfigEntryState.SETUP_IN_PROGRESS
        entry.entry_id = "test_entry_id"
        entry.data = MOCK_ENTRY_DATA.copy()
        entry.options = MOCK_ENTRY_OPTIONS.copy()
        entry.async_on_unload = MagicMock()

        # Return multiple devices
        mock_api.device.get_devices.return_value = MOCK_DEVICES

        # Return different device info for each device ID
        def get_device_info_side_effect(device_id: str) -> dict:
            if device_id == MOCK_DEVICE_ID:
                return MOCK_DEVICE_INFO
            if device_id == MOCK_DEVICE_ID_2:
                return MOCK_DEVICE_INFO_2
            raise ValueError(f"Unknown device ID: {device_id}")

        mock_api.device.get_device_info = AsyncMock(
            side_effect=get_device_info_side_effect
        )

        with (
            patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=MagicMock(),
            ),
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ),
        ):
            await async_setup_entry(hass, entry)

        assert len(entry.runtime_data.devices) == 2
        assert MOCK_DEVICE_ID in entry.runtime_data.devices
        assert MOCK_DEVICE_ID_2 in entry.runtime_data.devices
        assert len(entry.runtime_data.known_devices) == 2

    async def test_setup_forwards_platforms(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test setup forwards all platforms."""
        entry = MagicMock()
        entry.state = ConfigEntryState.SETUP_IN_PROGRESS
        entry.entry_id = "test_entry_id"
        entry.data = MOCK_ENTRY_DATA.copy()
        entry.options = MOCK_ENTRY_OPTIONS.copy()
        entry.async_on_unload = MagicMock()

        with (
            patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=MagicMock(),
            ),
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ) as mock_forward,
        ):
            await async_setup_entry(hass, entry)

        mock_forward.assert_called_once()
        call_args = mock_forward.call_args
        assert call_args[0][0] == entry
        # Check all platforms are forwarded
        forwarded_platforms = call_args[0][1]
        assert Platform.LOCK in forwarded_platforms
        assert Platform.SENSOR in forwarded_platforms
        assert Platform.SWITCH in forwarded_platforms

    async def test_setup_starts_device_discovery_timer(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test setup starts periodic device discovery timer."""
        entry = MagicMock()
        entry.state = ConfigEntryState.SETUP_IN_PROGRESS
        entry.entry_id = "test_entry_id"
        entry.data = MOCK_ENTRY_DATA.copy()
        entry.options = MOCK_ENTRY_OPTIONS.copy()
        entry.async_on_unload = MagicMock()

        cancel_mock = MagicMock()

        with (
            patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=cancel_mock,
            ) as mock_track,
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ),
        ):
            await async_setup_entry(hass, entry)

        mock_track.assert_called_once()
        assert entry.runtime_data.cancel_device_discovery == cancel_mock


# =============================================================================
# Setup Error Handling Tests
# =============================================================================


class TestSetupErrorHandling:
    """Tests for error handling during setup."""

    async def test_setup_raises_auth_failed_on_unauthenticated(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test setup raises ConfigEntryAuthFailed on authentication failure."""
        entry = MagicMock()
        entry.state = ConfigEntryState.SETUP_IN_PROGRESS
        entry.entry_id = "test_entry_id"
        entry.data = MOCK_ENTRY_DATA.copy()
        entry.options = MOCK_ENTRY_OPTIONS.copy()
        entry.title = "Test Entry"

        mock_api.async_authenticate_with_tokens.side_effect = Unauthenticated(
            "Token expired"
        )

        with pytest.raises(ConfigEntryAuthFailed):
            await async_setup_entry(hass, entry)

    async def test_setup_raises_not_ready_on_request_error(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test setup raises ConfigEntryNotReady on connection failure."""
        entry = MagicMock()
        entry.state = ConfigEntryState.SETUP_IN_PROGRESS
        entry.entry_id = "test_entry_id"
        entry.data = MOCK_ENTRY_DATA.copy()
        entry.options = MOCK_ENTRY_OPTIONS.copy()

        mock_api.async_authenticate_with_tokens.side_effect = RequestError(
            "Connection failed"
        )

        with pytest.raises(ConfigEntryNotReady):
            await async_setup_entry(hass, entry)

    async def test_setup_raises_not_ready_on_auth_timeout(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test setup raises ConfigEntryNotReady on auth TimeoutError (#122)."""
        entry = MagicMock()
        entry.state = ConfigEntryState.SETUP_IN_PROGRESS
        entry.entry_id = "test_entry_id"
        entry.data = MOCK_ENTRY_DATA.copy()
        entry.options = MOCK_ENTRY_OPTIONS.copy()

        mock_api.async_authenticate_with_tokens.side_effect = TimeoutError()

        with pytest.raises(ConfigEntryNotReady):
            await async_setup_entry(hass, entry)

    async def test_setup_updates_tokens_when_refreshed(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test token callback updates config entry when tokens are refreshed."""
        # Use MockConfigEntry with add_to_hass to enable async_update_entry
        entry = MockConfigEntry(
            domain=DOMAIN,
            entry_id="test_entry_id",
            data={
                **MOCK_ENTRY_DATA,
                CONF_ACCESS_TOKEN: "old_access_token",
            },
            options=MOCK_ENTRY_OPTIONS.copy(),
            version=6,
        )
        entry.add_to_hass(hass)
        entry._async_set_state(hass, ConfigEntryState.SETUP_IN_PROGRESS, None)

        # Capture the token_update_callback that will be passed to API
        captured_callback = None

        def capture_callback(*args, **kwargs):
            nonlocal captured_callback
            captured_callback = kwargs.get("token_update_callback")
            return mock_api

        with patch(
            "custom_components.kwikset.API",
            side_effect=capture_callback,
        ):
            with patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=MagicMock(),
            ):
                with patch.object(
                    hass.config_entries,
                    "async_forward_entry_setups",
                    new_callable=AsyncMock,
                ):
                    await async_setup_entry(hass, entry)

        # Verify callback was registered
        assert captured_callback is not None

        # Simulate token refresh via callback
        await captured_callback("new_id_token", "new_access_token", "new_refresh_token")

        # Verify tokens were updated via callback
        assert entry.data.get(CONF_ACCESS_TOKEN) == "new_access_token"
        assert entry.data.get(CONF_REFRESH_TOKEN) == "new_refresh_token"
        # No backup-region tokens held: stored as None
        assert entry.data.get(CONF_REFRESH_TOKEN_SECONDARY) is None

    async def test_setup_persists_and_restores_secondary_tokens(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Backup-region tokens are persisted by the callback and passed on setup."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            entry_id="test_entry_id",
            data={**MOCK_ENTRY_DATA, CONF_REFRESH_TOKEN_SECONDARY: "stored_secondary"},
            options=MOCK_ENTRY_OPTIONS.copy(),
            version=6,
        )
        entry.add_to_hass(hass)
        entry._async_set_state(hass, ConfigEntryState.SETUP_IN_PROGRESS, None)

        captured_callback = None

        def capture_callback(*args, **kwargs):
            nonlocal captured_callback
            captured_callback = kwargs.get("token_update_callback")
            return mock_api

        with (
            patch("custom_components.kwikset.API", side_effect=capture_callback),
            patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=MagicMock(),
            ),
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ),
        ):
            await async_setup_entry(hass, entry)

        # Stored secondary refresh token is handed to the library
        kwargs = mock_api.async_authenticate_with_tokens.call_args.kwargs
        assert kwargs["refresh_token_secondary"] == "stored_secondary"

        # Callback reads the backup tokens off the client
        mock_api.id_token_secondary = "sec_id"
        mock_api.access_token_secondary = "sec_access"
        mock_api.refresh_token_secondary = "sec_refresh"
        assert captured_callback is not None
        await captured_callback("new_id_token", "new_access_token", "new_refresh_token")
        assert entry.data[CONF_ID_TOKEN_SECONDARY] == "sec_id"
        assert entry.data[CONF_ACCESS_TOKEN_SECONDARY] == "sec_access"
        assert entry.data[CONF_REFRESH_TOKEN_SECONDARY] == "sec_refresh"

    async def test_setup_without_secondary_token_passes_none(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Entries created before aiokwikset 0.8.0 have no secondary token."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            entry_id="test_entry_id",
            data=MOCK_ENTRY_DATA.copy(),
            options=MOCK_ENTRY_OPTIONS.copy(),
            version=6,
        )
        entry.add_to_hass(hass)
        entry._async_set_state(hass, ConfigEntryState.SETUP_IN_PROGRESS, None)
        with (
            patch("custom_components.kwikset.API", return_value=mock_api),
            patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=MagicMock(),
            ),
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ),
        ):
            await async_setup_entry(hass, entry)
        kwargs = mock_api.async_authenticate_with_tokens.call_args.kwargs
        assert kwargs["refresh_token_secondary"] is None


# =============================================================================
# Unload Entry Tests
# =============================================================================


class TestAsyncUnloadEntry:
    """Tests for async_unload_entry function."""

    async def test_unload_returns_true_on_success(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test unload returns True on successful cleanup."""
        entry = MagicMock()
        entry.state = ConfigEntryState.SETUP_IN_PROGRESS
        entry.entry_id = "test_entry_id"
        entry.data = MOCK_ENTRY_DATA.copy()
        entry.options = MOCK_ENTRY_OPTIONS.copy()
        entry.async_on_unload = MagicMock()

        # Set up first
        with (
            patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=MagicMock(),
            ),
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ),
        ):
            await async_setup_entry(hass, entry)

        # Unload
        with patch.object(
            hass.config_entries, "async_unload_platforms", new_callable=AsyncMock
        ) as mock_unload:
            mock_unload.return_value = True
            result = await async_unload_entry(hass, entry)

        assert result is True

    async def test_unload_cancels_discovery_timer(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test unload cancels device discovery timer."""
        entry = MagicMock()
        entry.state = ConfigEntryState.SETUP_IN_PROGRESS
        entry.entry_id = "test_entry_id"
        entry.data = MOCK_ENTRY_DATA.copy()
        entry.options = MOCK_ENTRY_OPTIONS.copy()
        entry.async_on_unload = MagicMock()

        cancel_mock = MagicMock()

        # Set up with discovery timer
        with (
            patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=cancel_mock,
            ),
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ),
        ):
            await async_setup_entry(hass, entry)

        # Verify timer is registered
        assert entry.runtime_data.cancel_device_discovery is not None

        # Unload
        with patch.object(
            hass.config_entries, "async_unload_platforms", new_callable=AsyncMock
        ) as mock_unload:
            mock_unload.return_value = True
            await async_unload_entry(hass, entry)

        # Verify timer was cancelled
        cancel_mock.assert_called_once()
        assert entry.runtime_data.cancel_device_discovery is None

    async def test_unload_unloads_all_platforms(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test unload unloads all platforms."""
        entry = MagicMock()
        entry.state = ConfigEntryState.SETUP_IN_PROGRESS
        entry.entry_id = "test_entry_id"
        entry.data = MOCK_ENTRY_DATA.copy()
        entry.options = MOCK_ENTRY_OPTIONS.copy()
        entry.async_on_unload = MagicMock()

        # Set up first
        with (
            patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=MagicMock(),
            ),
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ),
        ):
            await async_setup_entry(hass, entry)

        # Unload
        with patch.object(
            hass.config_entries, "async_unload_platforms", new_callable=AsyncMock
        ) as mock_unload:
            mock_unload.return_value = True
            await async_unload_entry(hass, entry)

        mock_unload.assert_called_once_with(entry, PLATFORMS)


# =============================================================================
# Migration Tests
# =============================================================================


class TestAsyncMigrateEntry:
    """Tests for async_migrate_entry function."""

    async def test_migrate_from_v1_to_v6(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test migration from version 1 to current version.

        Note: This test uses MagicMock because the source code's v1 migration
        directly sets config_entry.version, which isn't allowed for real
        ConfigEntry objects in modern Home Assistant.
        """
        # Use MagicMock for v1 migration because source code directly sets version
        entry = MagicMock()
        entry.state = ConfigEntryState.SETUP_IN_PROGRESS
        entry.version = 1
        entry.data = {
            CONF_HOME_ID: MOCK_HOME_ID,
            CONF_REFRESH_TOKEN: MOCK_REFRESH_TOKEN,
        }
        entry.options = {}
        entry.entry_id = "mock_entry_id"

        # Create a mock that actually updates the entry version
        def update_entry_side_effect(config_entry, **kwargs):
            if "version" in kwargs:
                config_entry.version = kwargs["version"]
            if "data" in kwargs:
                config_entry.data = kwargs["data"]
            if "options" in kwargs:
                config_entry.options = kwargs["options"]

        # Mock async_update_entry since MagicMock isn't a real entry
        with patch.object(
            hass.config_entries,
            "async_update_entry",
            side_effect=update_entry_side_effect,
        ):
            result = await async_migrate_entry(hass, entry)

        assert result is True
        assert entry.version == 6

    async def test_migrate_from_v2_adds_access_token(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test migration from v2 adds access token."""
        # Use MockConfigEntry for proper registration
        entry = MockConfigEntry(
            domain=DOMAIN,
            entry_id="test_entry_id",
            version=2,
            data={
                CONF_HOME_ID: MOCK_HOME_ID,
                CONF_REFRESH_TOKEN: MOCK_REFRESH_TOKEN,
            },
        )
        entry.add_to_hass(hass)

        result = await async_migrate_entry(hass, entry)

        assert result is True
        # Verify access token was added
        assert CONF_ACCESS_TOKEN in entry.data

    async def test_migrate_from_v3_adds_refresh_interval(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test migration from v3 adds refresh interval."""
        # Use MockConfigEntry for proper registration
        entry = MockConfigEntry(
            domain=DOMAIN,
            entry_id="test_entry_id",
            version=3,
            data={
                CONF_HOME_ID: MOCK_HOME_ID,
                CONF_ACCESS_TOKEN: MOCK_ACCESS_TOKEN,
                CONF_REFRESH_TOKEN: MOCK_REFRESH_TOKEN,
            },
        )
        entry.add_to_hass(hass)

        result = await async_migrate_entry(hass, entry)

        assert result is True
        # Verify refresh interval was added
        assert CONF_REFRESH_INTERVAL in entry.data

    async def test_migrate_returns_true_for_current_version(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test migration returns True for already current version."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            entry_id="test_entry_id",
            version=6,
            data=MOCK_ENTRY_DATA.copy(),
        )
        entry.add_to_hass(hass)

        result = await async_migrate_entry(hass, entry)

        assert result is True


# =============================================================================
# Runtime Data Tests
# =============================================================================


class TestKwiksetRuntimeData:
    """Tests for KwiksetRuntimeData dataclass."""

    def test_runtime_data_has_required_fields(self) -> None:
        """Test runtime data has all required fields."""
        client = MagicMock()
        runtime_data = KwiksetRuntimeData(client=client)

        assert hasattr(runtime_data, "client")
        assert hasattr(runtime_data, "devices")
        assert hasattr(runtime_data, "known_devices")
        assert hasattr(runtime_data, "cancel_device_discovery")

    def test_runtime_data_defaults(self) -> None:
        """Test runtime data has correct default values."""
        client = MagicMock()
        runtime_data = KwiksetRuntimeData(client=client)

        assert runtime_data.client == client
        assert runtime_data.devices == {}
        assert runtime_data.known_devices == set()
        assert runtime_data.cancel_device_discovery is None

    def test_runtime_data_with_values(self) -> None:
        """Test runtime data stores values correctly."""
        client = MagicMock()
        devices = {MOCK_DEVICE_ID: MagicMock()}
        known = {MOCK_DEVICE_ID}
        cancel = MagicMock()

        runtime_data = KwiksetRuntimeData(
            client=client,
            devices=devices,
            known_devices=known,
            cancel_device_discovery=cancel,
        )

        assert runtime_data.client == client
        assert len(runtime_data.devices) == 1
        assert MOCK_DEVICE_ID in runtime_data.known_devices
        assert runtime_data.cancel_device_discovery == cancel


# =============================================================================
# Platforms Constant Tests
# =============================================================================


class TestPlatformsConstant:
    """Tests for PLATFORMS constant."""

    def test_platforms_contains_lock(self) -> None:
        """Test PLATFORMS includes lock platform."""
        assert Platform.LOCK in PLATFORMS

    def test_platforms_contains_sensor(self) -> None:
        """Test PLATFORMS includes sensor platform."""
        assert Platform.SENSOR in PLATFORMS

    def test_platforms_contains_switch(self) -> None:
        """Test PLATFORMS includes switch platform."""
        assert Platform.SWITCH in PLATFORMS

    def test_platforms_contains_event(self) -> None:
        """Test PLATFORMS includes event platform."""
        assert Platform.EVENT in PLATFORMS

    def test_platforms_count(self) -> None:
        """Test PLATFORMS has exactly 5 platforms."""
        assert len(PLATFORMS) == 5
        assert Platform.BINARY_SENSOR in PLATFORMS


# =============================================================================
# Coordinator Interval Tests
# =============================================================================


class TestCoordinatorInterval:
    """Tests for coordinator update interval configuration."""

    async def test_coordinator_uses_default_interval(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test coordinators use default refresh interval when websocket is off."""
        entry = MagicMock()
        entry.state = ConfigEntryState.SETUP_IN_PROGRESS
        entry.entry_id = "test_entry_id"
        entry.data = MOCK_ENTRY_DATA.copy()
        entry.options = {}  # No custom interval
        entry.async_on_unload = MagicMock()

        # Disable websocket so interval stays at user config
        mock_api.subscriptions.async_subscribe_device.side_effect = Exception(
            "disabled"
        )

        with (
            patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=MagicMock(),
            ),
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ),
        ):
            await async_setup_entry(hass, entry)

        for coordinator in entry.runtime_data.devices.values():
            assert coordinator.update_interval == timedelta(
                seconds=DEFAULT_REFRESH_INTERVAL
            )

    async def test_coordinator_uses_custom_interval(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test coordinators use custom refresh interval when websocket is off."""
        custom_interval = 45
        entry = MagicMock()
        entry.state = ConfigEntryState.SETUP_IN_PROGRESS
        entry.entry_id = "test_entry_id"
        entry.data = MOCK_ENTRY_DATA.copy()
        entry.options = {CONF_REFRESH_INTERVAL: custom_interval}
        entry.async_on_unload = MagicMock()

        # Disable websocket so interval stays at user config
        mock_api.subscriptions.async_subscribe_device.side_effect = Exception(
            "disabled"
        )

        with (
            patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=MagicMock(),
            ),
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ),
        ):
            await async_setup_entry(hass, entry)

        for coordinator in entry.runtime_data.devices.values():
            assert coordinator.update_interval == timedelta(seconds=custom_interval)


# =============================================================================
# V4 to V5 Migration Test
# =============================================================================


class TestMigrateV4ToV5:
    """Tests for v4 to v5 migration."""

    async def test_migrate_from_v4_adds_id_token(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test migration from v4 adds CONF_ID_TOKEN."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            entry_id="test_entry_id",
            version=4,
            data={
                CONF_HOME_ID: MOCK_HOME_ID,
                CONF_ACCESS_TOKEN: MOCK_ACCESS_TOKEN,
                CONF_REFRESH_TOKEN: MOCK_REFRESH_TOKEN,
                CONF_REFRESH_INTERVAL: DEFAULT_REFRESH_INTERVAL,
            },
            options={CONF_REFRESH_INTERVAL: DEFAULT_REFRESH_INTERVAL},
        )
        entry.add_to_hass(hass)

        result = await async_migrate_entry(hass, entry)

        assert result is True
        assert entry.version == 6
        assert CONF_ID_TOKEN in entry.data
        assert entry.data[CONF_ID_TOKEN] == ""

    async def test_migrate_from_v4_preserves_existing_id_token(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test migration from v4 preserves existing CONF_ID_TOKEN if present."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            entry_id="test_entry_id",
            version=4,
            data={
                CONF_HOME_ID: MOCK_HOME_ID,
                CONF_ACCESS_TOKEN: MOCK_ACCESS_TOKEN,
                CONF_REFRESH_TOKEN: MOCK_REFRESH_TOKEN,
                CONF_REFRESH_INTERVAL: DEFAULT_REFRESH_INTERVAL,
                CONF_ID_TOKEN: "existing_id_token",
            },
            options={CONF_REFRESH_INTERVAL: DEFAULT_REFRESH_INTERVAL},
        )
        entry.add_to_hass(hass)

        result = await async_migrate_entry(hass, entry)

        assert result is True
        assert entry.version == 6
        assert entry.data[CONF_ID_TOKEN] == "existing_id_token"


# =============================================================================
# V5 to V6 Migration Tests
# =============================================================================


class TestMigrateV5ToV6:
    """Tests for v5 to v6 migration."""

    async def test_migrate_from_v5_updates_default_interval(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test migration from v5 to v6 just bumps version without changing interval."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            entry_id="test_entry_id",
            version=5,
            data=MOCK_ENTRY_DATA.copy(),
            options={CONF_REFRESH_INTERVAL: 30},
        )
        entry.add_to_hass(hass)

        result = await async_migrate_entry(hass, entry)

        assert result is True
        assert entry.version == 6
        assert entry.options[CONF_REFRESH_INTERVAL] == 30

    async def test_migrate_from_v5_preserves_custom_interval(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test migration from v5 preserves custom intervals that aren't the old default."""
        custom_interval = 45
        entry = MockConfigEntry(
            domain=DOMAIN,
            entry_id="test_entry_id",
            version=5,
            data=MOCK_ENTRY_DATA.copy(),
            options={CONF_REFRESH_INTERVAL: custom_interval},
        )
        entry.add_to_hass(hass)

        result = await async_migrate_entry(hass, entry)

        assert result is True
        assert entry.version == 6
        assert entry.options[CONF_REFRESH_INTERVAL] == custom_interval

    async def test_migrate_from_v5_handles_missing_interval(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test migration from v5 handles entries without refresh_interval in options."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            entry_id="test_entry_id",
            version=5,
            data=MOCK_ENTRY_DATA.copy(),
            options={},
        )
        entry.add_to_hass(hass)

        result = await async_migrate_entry(hass, entry)

        assert result is True
        assert entry.version == 6


# =============================================================================
# Auto-Relogin with Stored Password Tests
# =============================================================================


class TestAutoReloginWithStoredPassword:
    """Tests for automatic re-login when tokens expire and password is stored."""

    async def test_auto_relogin_succeeds_with_stored_password(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test setup succeeds via auto-relogin when tokens expire and password is stored."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            entry_id="test_entry_id",
            data={
                **MOCK_ENTRY_DATA,
                CONF_STORED_PASSWORD: MOCK_PASSWORD,
            },
            options=MOCK_ENTRY_OPTIONS.copy(),
            version=6,
        )
        entry.add_to_hass(hass)
        entry._async_set_state(hass, ConfigEntryState.SETUP_IN_PROGRESS, None)

        # First call (authenticate_with_tokens) fails, second call (async_login) succeeds
        mock_api.async_authenticate_with_tokens.side_effect = Unauthenticated(
            "Token expired"
        )
        mock_api.async_login = AsyncMock()  # succeeds

        with (
            patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=MagicMock(),
            ),
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ),
        ):
            result = await async_setup_entry(hass, entry)

        assert result is True
        mock_api.async_login.assert_called_once_with(MOCK_EMAIL, MOCK_PASSWORD)

    async def test_auto_relogin_fails_raises_auth_failed(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test setup raises ConfigEntryAuthFailed when auto-relogin fails."""
        entry = MagicMock()
        entry.state = ConfigEntryState.SETUP_IN_PROGRESS
        entry.entry_id = "test_entry_id"
        entry.data = {
            **MOCK_ENTRY_DATA,
            CONF_STORED_PASSWORD: MOCK_PASSWORD,
        }
        entry.options = MOCK_ENTRY_OPTIONS.copy()
        entry.title = "Test Entry"

        mock_api.async_authenticate_with_tokens.side_effect = Unauthenticated(
            "Token expired"
        )
        mock_api.async_login.side_effect = Exception("Login failed")

        with pytest.raises(ConfigEntryAuthFailed):
            await async_setup_entry(hass, entry)

    async def test_no_stored_password_raises_auth_failed(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test setup raises ConfigEntryAuthFailed when no stored password exists."""
        entry = MagicMock()
        entry.state = ConfigEntryState.SETUP_IN_PROGRESS
        entry.entry_id = "test_entry_id"
        entry.data = MOCK_ENTRY_DATA.copy()  # No CONF_STORED_PASSWORD
        entry.options = MOCK_ENTRY_OPTIONS.copy()
        entry.title = "Test Entry"

        mock_api.async_authenticate_with_tokens.side_effect = Unauthenticated(
            "Token expired"
        )

        with pytest.raises(ConfigEntryAuthFailed):
            await async_setup_entry(hass, entry)

    async def test_auto_relogin_updates_tokens_on_success(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test auto-relogin persists new tokens after successful re-login."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            entry_id="test_entry_id",
            data={
                **MOCK_ENTRY_DATA,
                CONF_STORED_PASSWORD: MOCK_PASSWORD,
            },
            options=MOCK_ENTRY_OPTIONS.copy(),
            version=6,
        )
        entry.add_to_hass(hass)
        entry._async_set_state(hass, ConfigEntryState.SETUP_IN_PROGRESS, None)

        mock_api.async_authenticate_with_tokens.side_effect = Unauthenticated(
            "Token expired"
        )
        mock_api.async_login = AsyncMock()

        # Set new token values after re-login
        mock_api.id_token = "new_id_token"
        mock_api.access_token = "new_access_token"
        mock_api.refresh_token = "new_refresh_token"

        with (
            patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=MagicMock(),
            ),
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ),
        ):
            result = await async_setup_entry(hass, entry)

        assert result is True
        assert entry.data[CONF_ID_TOKEN] == "new_id_token"
        assert entry.data[CONF_ACCESS_TOKEN] == "new_access_token"
        assert entry.data[CONF_REFRESH_TOKEN] == "new_refresh_token"


# =============================================================================
# WebSocket Subscription Tests
# =============================================================================


@pytest.mark.needs_real_websocket
class TestWebSocketSubscription:
    """Tests for WebSocket real-time event subscription."""

    @staticmethod
    def _make_entry(hass: HomeAssistant) -> MagicMock:
        """Create a MagicMock entry that can schedule background tasks.

        ``async_create_background_task`` is wired to ``hass.async_create_task``
        so that ``_async_setup_websocket`` actually runs during the test.
        """
        entry = MagicMock()
        entry.state = ConfigEntryState.SETUP_IN_PROGRESS
        entry.entry_id = "test_entry_id"
        entry.data = MOCK_ENTRY_DATA.copy()
        entry.options = MOCK_ENTRY_OPTIONS.copy()
        entry.async_on_unload = MagicMock()
        entry.async_create_background_task = lambda h, coro, name=None, **kw: (
            h.async_create_task(coro)
        )
        return entry

    async def test_websocket_subscription_setup(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test WebSocket subscription is set up during entry setup."""
        from custom_components.kwikset.const import WEBSOCKET_FALLBACK_POLL_INTERVAL

        entry = self._make_entry(hass)

        with (
            patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=MagicMock(),
            ),
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ),
        ):
            result = await async_setup_entry(hass, entry)
            await hass.async_block_till_done()

        assert result is True
        mock_api.subscriptions.set_callback.assert_called_once()
        mock_api.subscriptions.async_subscribe_device.assert_called_once_with(
            MOCK_EMAIL
        )
        assert entry.runtime_data.websocket_subscribed is True

        # Polling should be slowed to heartbeat interval
        for coordinator in entry.runtime_data.devices.values():
            assert coordinator.update_interval == timedelta(
                seconds=WEBSOCKET_FALLBACK_POLL_INTERVAL
            )

        # Disconnect/reconnect callbacks should be registered
        mock_api.subscriptions.set_on_disconnect.assert_called_once()
        mock_api.subscriptions.set_on_reconnect.assert_called_once()

    async def test_websocket_disconnect_restores_user_polling(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test that websocket disconnect restores the user-configured polling interval."""
        from custom_components.kwikset.const import WEBSOCKET_FALLBACK_POLL_INTERVAL

        entry = self._make_entry(hass)

        with (
            patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=MagicMock(),
            ),
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ),
        ):
            await async_setup_entry(hass, entry)
            await hass.async_block_till_done()

        # Verify WS is active and polling is at heartbeat
        assert entry.runtime_data.websocket_subscribed is True
        for coordinator in entry.runtime_data.devices.values():
            assert coordinator.update_interval == timedelta(
                seconds=WEBSOCKET_FALLBACK_POLL_INTERVAL
            )

        # Simulate disconnect by calling the registered callback
        disconnect_cb = mock_api.subscriptions.set_on_disconnect.call_args[0][0]
        disconnect_cb()

        # websocket_subscribed should be False and polling restored to user interval
        assert entry.runtime_data.websocket_subscribed is False
        for coordinator in entry.runtime_data.devices.values():
            assert coordinator.update_interval == timedelta(
                seconds=DEFAULT_REFRESH_INTERVAL
            )

    async def test_websocket_reconnect_restores_heartbeat_polling(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test that websocket reconnect switches back to heartbeat polling and refreshes."""
        from custom_components.kwikset.const import WEBSOCKET_FALLBACK_POLL_INTERVAL

        entry = self._make_entry(hass)

        with (
            patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=MagicMock(),
            ),
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ),
        ):
            await async_setup_entry(hass, entry)
            await hass.async_block_till_done()

        # Simulate disconnect first
        disconnect_cb = mock_api.subscriptions.set_on_disconnect.call_args[0][0]
        disconnect_cb()
        assert entry.runtime_data.websocket_subscribed is False

        # Mock async_request_refresh on coordinators to verify catch-up refresh
        for coordinator in entry.runtime_data.devices.values():
            coordinator.async_request_refresh = AsyncMock()

        # Simulate reconnect
        reconnect_cb = mock_api.subscriptions.set_on_reconnect.call_args[0][0]
        reconnect_cb()

        # websocket_subscribed should be True, polling at heartbeat, and refresh scheduled
        assert entry.runtime_data.websocket_subscribed is True
        for coordinator in entry.runtime_data.devices.values():
            assert coordinator.update_interval == timedelta(
                seconds=WEBSOCKET_FALLBACK_POLL_INTERVAL
            )

        # Give the event loop a chance to run the async_create_task calls
        await hass.async_block_till_done()

        for coordinator in entry.runtime_data.devices.values():
            coordinator.async_request_refresh.assert_awaited_once()

    async def test_websocket_disconnect_ignored_when_already_disconnected(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test that a duplicate disconnect callback is a no-op."""
        entry = self._make_entry(hass)

        # Disable websocket so subscription fails
        mock_api.subscriptions.async_subscribe_device.side_effect = Exception(
            "disabled"
        )

        with (
            patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=MagicMock(),
            ),
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ),
        ):
            await async_setup_entry(hass, entry)
            await hass.async_block_till_done()

        assert entry.runtime_data.websocket_subscribed is False

        # Calling disconnect callback when already disconnected should be a no-op
        disconnect_cb = mock_api.subscriptions.set_on_disconnect.call_args[0][0]
        disconnect_cb()

        # Should still be False, no crash
        assert entry.runtime_data.websocket_subscribed is False
        for coordinator in entry.runtime_data.devices.values():
            assert coordinator.update_interval == timedelta(
                seconds=DEFAULT_REFRESH_INTERVAL
            )

    async def test_websocket_subscription_failure_falls_back_to_polling(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test setup succeeds even if WebSocket subscription fails."""
        entry = self._make_entry(hass)

        # Make subscription fail
        mock_api.subscriptions.async_subscribe_device.side_effect = Exception(
            "WebSocket connection failed"
        )

        with (
            patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=MagicMock(),
            ),
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ),
        ):
            result = await async_setup_entry(hass, entry)
            await hass.async_block_till_done()

        # Setup should still succeed (polling fallback)
        assert result is True
        # WebSocket should not be marked as subscribed since subscription failed
        assert entry.runtime_data.websocket_subscribed is False

        # Polling interval should remain at user-configured value
        for coordinator in entry.runtime_data.devices.values():
            assert coordinator.update_interval == timedelta(
                seconds=DEFAULT_REFRESH_INTERVAL
            )

    async def test_websocket_unsubscribe_on_unload(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test WebSocket subscription is cancelled during unload."""
        entry = self._make_entry(hass)

        with (
            patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=MagicMock(),
            ),
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ),
        ):
            await async_setup_entry(hass, entry)
            await hass.async_block_till_done()

        # Verify subscription was set up
        assert entry.runtime_data.websocket_subscribed is True

        # Unload
        with patch.object(
            hass.config_entries, "async_unload_platforms", new_callable=AsyncMock
        ) as mock_unload:
            mock_unload.return_value = True
            await async_unload_entry(hass, entry)

        assert entry.runtime_data.websocket_subscribed is False
        mock_api.subscriptions.async_unsubscribe.assert_awaited_once()

    async def test_websocket_event_unknown_event_name(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Verify that events with a name other than onManageDevice are ignored."""
        entry = self._make_entry(hass)

        with (
            patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=MagicMock(),
            ),
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ),
        ):
            await async_setup_entry(hass, entry)
            await hass.async_block_till_done()

        # Capture the callback registered with set_callback
        callback_fn = mock_api.subscriptions.set_callback.call_args[0][0]

        # Record coordinator data before the event
        coordinator = entry.runtime_data.devices[MOCK_DEVICE_ID]
        original_status = coordinator.data["door_status"]

        # Send event with unknown name — should be silently ignored
        callback_fn(
            "unknownEvent",
            {"unknownEvent": {"deviceid": MOCK_DEVICE_ID, "devicestatus": "Unlocked"}},
        )

        # Coordinator data should NOT have changed
        assert coordinator.data["door_status"] == original_status

    async def test_websocket_event_missing_device_id(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Verify that onManageDevice events without deviceid are handled gracefully."""
        entry = self._make_entry(hass)

        with (
            patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=MagicMock(),
            ),
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ),
        ):
            await async_setup_entry(hass, entry)
            await hass.async_block_till_done()

        callback_fn = mock_api.subscriptions.set_callback.call_args[0][0]

        coordinator = entry.runtime_data.devices[MOCK_DEVICE_ID]
        original_status = coordinator.data["door_status"]

        # Send onManageDevice event WITHOUT deviceid — should be ignored
        callback_fn(
            "onManageDevice",
            {"onManageDevice": {"devicestatus": "Unlocked"}},
        )

        assert coordinator.data["door_status"] == original_status

    async def test_websocket_event_unknown_device_id(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Verify that events for an unknown device_id are handled gracefully."""
        entry = self._make_entry(hass)

        with (
            patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=MagicMock(),
            ),
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ),
        ):
            await async_setup_entry(hass, entry)
            await hass.async_block_till_done()

        callback_fn = mock_api.subscriptions.set_callback.call_args[0][0]

        # Send event for a device_id not in the coordinator dict — should be ignored
        callback_fn(
            "onManageDevice",
            {
                "onManageDevice": {
                    "deviceid": "nonexistent_device",
                    "devicestatus": "Unlocked",
                }
            },
        )

        # No coordinator should have been updated (existing ones unchanged)
        coordinator = entry.runtime_data.devices[MOCK_DEVICE_ID]
        assert coordinator.data["door_status"] == "Locked"

    async def test_websocket_event_nested_payload_unwrapped(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test real websocket payload with nested onManageDevice dict is unwrapped."""
        entry = self._make_entry(hass)

        with (
            patch(
                "custom_components.kwikset.async_track_time_interval",
                return_value=MagicMock(),
            ),
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                new_callable=AsyncMock,
            ),
        ):
            await async_setup_entry(hass, entry)
            await hass.async_block_till_done()

        callback_fn = mock_api.subscriptions.set_callback.call_args[0][0]
        coordinator = entry.runtime_data.devices[MOCK_DEVICE_ID]

        # Real-world payload format: fields nested under event name key
        callback_fn(
            "onManageDevice",
            {
                "onManageDevice": {
                    "deviceid": MOCK_DEVICE_ID,
                    "devicestatus": "Unlocked",
                    "batterypercentage": None,
                    "audiostatus": "false",
                    "ledstatus": None,
                    "securescreenstatus": "true",
                }
            },
        )

        # devicestatus should be applied
        assert coordinator.data["door_status"] == "Unlocked"
        # None battery should NOT overwrite existing value
        assert coordinator.data["battery_percentage"] == 85
        # audiostatus "false" should be applied
        assert coordinator.data["audio_status"] is False
        # None ledstatus should NOT overwrite existing value
        assert coordinator.data["led_status"] is True
        # securescreenstatus "true" should be applied
        assert coordinator.data["secure_screen_status"] is True

        # Let the async_create_task from handle_realtime_event run so that
        # async_request_refresh() executes and the debouncer timer is created.
        await hass.async_block_till_done()

        # Flush the debouncer timer created by the history refresh request
        # triggered by the door status change (Locked → Unlocked).
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=15))
        await hass.async_block_till_done()


# =============================================================================
# Periodic Device Discovery Error Handling (issue #133)
# =============================================================================


def _discovery_entry(client: MagicMock, data: dict | None = None) -> MagicMock:
    """Build a config entry mock with runtime data for discovery tests."""
    entry = MagicMock()
    entry.entry_id = "test_entry_id"
    entry.title = "Test Home"
    entry.data = data or MOCK_ENTRY_DATA.copy()
    entry.runtime_data = KwiksetRuntimeData(
        client=client, known_devices={device["deviceid"] for device in MOCK_DEVICES}
    )
    return entry


class TestDeviceDiscoveryErrors:
    """Tests for errors raised by the periodic device discovery timer."""

    @pytest.mark.parametrize(
        "error", [Unauthenticated("Forbidden"), TokenExpiredError("expired")]
    )
    async def test_auth_error_starts_reauth(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
        error: Exception,
    ) -> None:
        """Test an auth error during discovery creates a repair and starts reauth."""
        mock_api.device.get_devices = AsyncMock(side_effect=error)
        entry = _discovery_entry(mock_api)

        with patch("custom_components.kwikset._create_auth_issue") as mock_issue:
            await _async_update_devices(hass, entry)

        mock_issue.assert_called_once_with(hass, entry)
        entry.async_start_reauth.assert_called_once_with(hass)

    async def test_auth_error_relogin_with_stored_password(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
    ) -> None:
        """Test a stored password re-login avoids reauth during discovery."""
        mock_api.device.get_devices = AsyncMock(
            side_effect=Unauthenticated("Forbidden")
        )
        entry = _discovery_entry(
            mock_api, {**MOCK_ENTRY_DATA, CONF_STORED_PASSWORD: MOCK_PASSWORD}
        )

        with (
            patch(
                "custom_components.kwikset.async_relogin_with_stored_password",
                new_callable=AsyncMock,
                return_value=True,
            ) as mock_relogin,
            patch("custom_components.kwikset._create_auth_issue") as mock_issue,
        ):
            await _async_update_devices(hass, entry)

        mock_relogin.assert_awaited_once_with(hass, entry, mock_api)
        mock_issue.assert_not_called()
        entry.async_start_reauth.assert_not_called()

    async def test_connection_error_logs_once_and_recovery_once(
        self,
        hass: HomeAssistant,
        mock_api: MagicMock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Test repeated connection errors log one warning, then one recovery."""
        mock_api.device.get_devices = AsyncMock(side_effect=RequestError("timeout"))
        entry = _discovery_entry(mock_api)

        await _async_update_devices(hass, entry)
        await _async_update_devices(hass, entry)

        assert caplog.text.count("Unable to check for device changes") == 1
        assert entry.runtime_data.device_discovery_failed is True
        entry.async_start_reauth.assert_not_called()

        mock_api.device.get_devices = AsyncMock(return_value=MOCK_DEVICES)
        await _async_update_devices(hass, entry)
        await _async_update_devices(hass, entry)

        assert caplog.text.count("Device discovery recovered") == 1
        assert entry.runtime_data.device_discovery_failed is False
