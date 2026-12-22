# Kwikset Smart Locks for Home Assistant

[![License](https://img.shields.io/github/license/explosivo22/kwikset-ha?style=for-the-badge)](https://opensource.org/licenses/Apache-2.0)
[![hacs_badge](https://img.shields.io/badge/HACS-Custom-orange.svg?style=for-the-badge)](https://github.com/custom-components/hacs)
[![Validate](https://github.com/explosivo22/kwikset-ha/actions/workflows/validate.yml/badge.svg)](https://github.com/explosivo22/kwikset-ha/actions/workflows/validate.yml)
[![HA integration usage](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fanalytics.home-assistant.io%2Fcustom_integrations.json&query=%24.kwikset.total&style=for-the-badge&logo=home-assistant&label=integration%20usage&color=41BDF5)](https://analytics.home-assistant.io/custom_integrations.json)
[![Quality Scale](https://img.shields.io/badge/Quality%20Scale-Platinum-E5E4E2?style=for-the-badge)](https://developers.home-assistant.io/docs/core/integration-quality-scale)

<a href="https://www.buymeacoffee.com/Explosivo22" target="_blank"><img src="https://cdn.buymeacoffee.com/buttons/v2/default-blue.png" alt="Buy Me A Coffee" style="height: 60px !important;width: 217px !important;" ></a>

A custom Home Assistant integration for [Kwikset Smart Locks](https://www.kwikset.com/products/electronic/electronic-smart-locks) using the unofficial Kwikset cloud API. Control and monitor your Kwikset smart locks directly from Home Assistant.

---

## 🚨 Breaking Change Notice (v0.4.0)

> **⚠️ IMPORTANT: If you are upgrading from v0.3.x to v0.4.0, manual steps are required!**
>
> The integration folder has been renamed from `kwikset-ha` to `kwikset` to follow Home Assistant's domain naming conventions. **HACS cannot automatically upgrade** due to this change.
>
> **📖 [Read the Migration Guide](MIGRATION.md) before upgrading!**
>
> ### Quick Summary:
> 1. Remove the integration from Settings → Devices & Services
> 2. Uninstall via HACS
> 3. **Delete the old folder**: `custom_components/kwikset-ha`
> 4. Restart Home Assistant
> 5. Re-add the repository in HACS and download v0.4.0
> 6. Restart Home Assistant and re-configure the integration
>
> Your automations and entity IDs will continue to work after migration.

---

## 📋 Table of Contents

- [Breaking Change Notice (v0.4.0)](#-breaking-change-notice-v040)
- [Features](#-features)
- [Supported Devices](#-supported-devices)
- [Data Updates](#-data-updates)
- [Known Limitations](#️-known-limitations)
- [Requirements](#-requirements)
- [Installation](#-installation)
- [Configuration](#-configuration)
- [Entities](#-entities)
- [Use Cases & Automations](#-use-cases--automations)
- [Troubleshooting](#-troubleshooting)
- [Quality Scale Compliance](#-quality-scale-compliance)
- [Contributing](#-contributing)
- [Support](#-support)

---

## ✨ Features

### Lock Control
- **Lock/Unlock**: Control your Kwikset smart locks remotely
- **Real-time Status**: View lock state (locked/unlocked) with automatic polling
- **Battery Monitoring**: Track battery percentage with low battery alerts
- **Offline Detection**: A lock that loses power or connectivity (for example dead batteries) is shown as unavailable instead of its last known state

### Device Settings
- **LED Indicator**: Toggle the LED status light on/off
- **Audio Feedback**: Enable/disable keypad sounds
- **Secure Screen**: Control the secure screen display mode

### Smart Features
- **Multi-Home Support**: Configure multiple Kwikset homes in a single HA instance
- **Dynamic Device Discovery**: New locks are automatically detected every 5 minutes
- **Stale Device Removal**: Devices removed from your account are automatically cleaned up
- **MFA Support**: Full multi-factor authentication support (SMS and authenticator apps)
- **Proactive Token Refresh**: Authentication tokens are refreshed before expiry

### Connection Modes

| Mode | Description | Polling Interval |
|------|-------------|------------------|
| Cloud Polling | Connects via Kwikset cloud API | 15-60 seconds (configurable) |

> **Note**: This integration uses cloud polling only. Local/Bluetooth control is not supported as Kwikset does not provide a local API.

---

## 🔐 Supported Devices

This integration supports Kwikset smart locks that are compatible with the Kwikset app:

| Product Line | Models | Features |
|--------------|--------|----------|
| **Halo Series** | Halo, Halo Touch | WiFi, Fingerprint (Touch) |
| **Aura Series** | Aura | Bluetooth + WiFi Bridge |
| **Obsidian** | Obsidian | Bluetooth + WiFi Bridge |
| **Premis** | Premis | HomeKit, Bluetooth |
| **SmartCode** | 916, 914, 913 | Z-Wave/Zigbee (via Kwikset app) |

> **Compatibility**: Any lock that can be controlled via the [Kwikset iOS/Android app](https://www.kwikset.com/smart-locks/app) should work with this integration.

### Verified Working Models
- Kwikset Halo Touch (WiFi + Fingerprint)
- Kwikset Halo (WiFi)
- Kwikset Aura (Bluetooth + WiFi Bridge)

---

## 📡 Data Updates

This integration uses **cloud polling** to fetch device status from the Kwikset cloud API.

### Polling Behavior

| Aspect | Details |
|--------|---------|
| **Default Interval** | 30 seconds |
| **Configurable Range** | 15-60 seconds |
| **Update Method** | Cloud polling via Kwikset API |
| **Device Discovery** | Every 5 minutes (automatic) |

### How It Works

1. **State Polling**: The integration polls the Kwikset cloud API at your configured interval (default: 30 seconds) to fetch the current lock state, battery level, and settings. The lock state is the same `lockstatus` the Kwikset app shows, read from one request per home that all its locks share.

2. **Command Execution**: When you lock/unlock via Home Assistant, the command is sent to the Kwikset cloud, which then relays it to your lock over WiFi. The UI immediately shows "Locking" or "Unlocking" state for instant feedback.

3. **Device Discovery**: Every 5 minutes, the integration checks for new or removed devices and updates automatically.

4. **Token Refresh**: Authentication tokens are automatically refreshed before expiry (5 minutes buffer) to prevent authentication failures.

### Optimistic State Updates

When you issue a lock or unlock command, the integration uses **optimistic state updates** to provide immediate feedback:

1. **Instant Feedback**: The lock shows "Locking" or "Unlocking" state immediately after you click the button
2. **API Confirmation**: The actual command is sent to the Kwikset cloud and executed on the lock
3. **State Verification**: The integration polls the API to confirm the final state
4. **Timeout Protection**: If the API doesn't respond within 30 seconds, the optimistic state resets

This provides a responsive user experience while maintaining accurate state representation.

### Latency Considerations

- **State Updates**: Lock state changes made locally (keypad, fingerprint, physical key) may take up to your polling interval to appear in Home Assistant.
- **Command Latency**: Lock/unlock commands typically execute within 2-5 seconds, depending on your lock's WiFi connection.
- **No Push Updates**: The Kwikset API does not support push notifications, so all updates rely on polling.

> **Tip**: If you need faster status updates, reduce the polling interval to 15 seconds. This increases API requests but provides more responsive state updates.

---

## ⚠️ Known Limitations

This section describes known limitations of the integration (not bugs).

### API Limitations

| Limitation | Description |
|------------|-------------|
| **Cloud-Only** | No local control available. All communication goes through Kwikset's cloud servers. |
| **Unofficial API** | This integration uses an undocumented API that Kwikset may change without notice. |
| **No Push Updates** | The API doesn't support real-time push notifications. All updates rely on polling. |
| **Rate Limiting** | Excessive API calls may be rate-limited by Kwikset. Keep polling interval ≥15 seconds. |

### Feature Limitations

| Limitation | Description |
|------------|-------------|
| **No User Codes** | Managing user access codes is not supported. Use the Kwikset app for this. |
| **No Access Logs** | Access history/event logs are not available through the API. |
| **No Scheduling** | Built-in lock schedules cannot be managed. Use Home Assistant automations instead. |
| **No Bluetooth** | Direct Bluetooth communication is not supported; WiFi bridge is required. |
| **No HomeKit Sync** | HomeKit-paired locks must still use cloud API; HomeKit state is not synced. |

### Device Limitations

| Limitation | Description |
|------------|-------------|
| **Offline Detection** | Offline status relies on the connectivity flag the Kwikset cloud reports for the lock. If the cloud does not report it, the lock is treated as online. |
| **WiFi Required** | Locks must be connected to WiFi (directly or via bridge) for remote control. |
| **Home Required** | Locks must be assigned to a "Home" in the Kwikset app before they appear in this integration. |
| **Single Account** | Each Home Assistant instance should use one Kwikset account per home to avoid token conflicts. |

### Secure Screen Switch

The **Secure Screen** switch is disabled by default because:
- It's a less commonly used feature
- Reduces resource usage for users who don't need it
- Can be enabled manually in entity settings if needed

To enable: **Settings** → **Devices & Services** → **Kwikset** → Select your lock → **Entities** → Enable "Secure Screen"

---

## 📌 Requirements

### Prerequisites

1. **Kwikset Account**: A valid Kwikset account with your locks registered
   - Weiser (Canada) accounts are supported: sign in with the same email and password you use in the Weiser app. No region or brand selection is needed.
2. **Kwikset Home**: You must create a "Home" in the Kwikset app and add your locks to it
3. **Home Assistant**: Version 2026.12.0 or newer
4. **HACS**: For easy installation (optional but recommended)

### Important Notes

> ⚠️ **KWIKSET DOESN'T PROVIDE AN OFFICIALLY SUPPORTED API**
> 
> This integration uses an unofficial API. Kwikset may change their API at any time, which could temporarily break this integration.

> ⚠️ **HOME SETUP REQUIRED**
> 
> This integration only works if you have created a Home in the Kwikset app or have been invited to a Home. Locks must be assigned to a Home.

---

## 📦 Installation

> ⚠️ **Upgrading from v0.3.x?** See the [Migration Guide](MIGRATION.md) for required steps.

### Option 1: HACS (Recommended)

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=explosivo22&repository=kwikset-ha&category=integration)

1. Click the button above, or:
   - Open HACS in Home Assistant
   - Click "Integrations"
   - Click the three dots menu → "Custom repositories"
   - Add `https://github.com/explosivo22/kwikset-ha` as an Integration
2. Search for "Kwikset Smart Locks" and install
3. Restart Home Assistant
4. Continue to [Configuration](#-configuration)

### Option 2: Manual Installation

1. Download the latest release from [GitHub Releases](https://github.com/explosivo22/kwikset-ha/releases)
2. Extract and copy the `kwikset` folder to your `custom_components` directory:
   ```
   config/
   └── custom_components/
       └── kwikset/
           ├── __init__.py
           ├── config_flow.py
           ├── const.py
           └── ...
   ```
3. Restart Home Assistant
4. Continue to [Configuration](#-configuration)

> ⚠️ **Manual Installation Warning**: You won't receive automatic update notifications. Subscribe to repository releases for update alerts.

---

## ⚙️ Configuration

### Initial Setup

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=kwikset)

1. Click the button above, or:
   - Go to **Settings** → **Devices & Services**
   - Click **+ Add Integration**
   - Search for "Kwikset Smart Locks"
2. Enter your Kwikset account credentials (email and password)
3. If MFA is enabled, enter the verification code
4. Select the Kwikset Home to configure
5. Done! Your locks will appear as devices

### Installation Parameters

The following parameters are required during the integration setup:

| Parameter | Required | Description |
|-----------|----------|-------------|
| **Email** | Yes | The email address associated with your Kwikset account. This is the same email you use to log into the Kwikset mobile app. |
| **Password** | Yes | Your Kwikset account password. This is stored securely and used to authenticate with the Kwikset cloud API. |
| **Verification Code** | Conditional | A 6-digit code required if you have Multi-Factor Authentication (MFA) enabled on your Kwikset account. The code is sent via SMS or generated by your authenticator app, depending on your MFA configuration. |
| **Home** | Yes | Select which Kwikset home to configure. Each home is set up as a separate integration entry. Only homes that haven't been configured yet will be shown. |

> **Note**: Your credentials are used to authenticate with the Kwikset cloud API. Access and refresh tokens are stored locally and automatically renewed. Your password is only used during initial setup and reauthentication.

### Configuration Options

After setup, you can configure the integration options by going to **Settings** → **Devices & Services**, finding the Kwikset integration, and clicking **Configure**.

| Option | Description | Default | Range |
|--------|-------------|---------|-------|
| **Polling interval** | How often to poll the Kwikset cloud for device status updates. Lower values provide faster status updates but increase API requests. Higher values reduce API load but status updates will be less frequent. | 30 seconds | 15-60 seconds |

> **Tip**: A 30-second polling interval is recommended for most users. Reduce to 15 seconds if you need faster feedback, or increase to 60 seconds if you rarely check lock status remotely.

### Multiple Homes

To add additional Kwikset homes:
1. Go to **Settings** → **Devices & Services**
2. Click **+ Add Integration**
3. Search for "Kwikset Smart Locks"
4. Enter credentials and select the next home

Each home creates a separate integration entry.

---

## 🗑️ Removal

### Removing the Integration

To remove the Kwikset integration from Home Assistant:

1. Go to **Settings** → **Devices & Services**
2. Find the **Kwikset Smart Locks** integration
3. Click the three dots menu (⋮) on the integration card
4. Select **Delete**
5. Confirm the removal

This will remove all Kwikset devices and entities from Home Assistant. Your Kwikset account and locks are not affected.

### Uninstalling via HACS

To completely uninstall the integration:

1. First, remove the integration (steps above)
2. Open **HACS** → **Integrations**
3. Find "Kwikset Smart Locks"
4. Click the three dots menu (⋮)
5. Select **Remove** → **Remove**
6. Restart Home Assistant

### Manual Uninstallation

If you installed manually:

1. First, remove the integration from Settings (steps above)
2. Delete the `custom_components/kwikset` folder
3. Restart Home Assistant

---

## 🎛️ Entities

Each Kwikset lock creates the following entities:

### Lock Entity
| Entity | Type | Description |
|--------|------|-------------|
| `lock.<device_name>_lock` | Lock | Lock/unlock control and state |

### Sensor Entities
| Entity | Type | Category | Description |
|--------|------|----------|-------------|
| `sensor.<device_name>_battery` | Sensor | Diagnostic | Battery percentage (0-100%) |

### Binary Sensor Entities
| Entity | Type | Category | Description |
|--------|------|----------|-------------|
| `binary_sensor.<device_name>_connectivity` | Binary sensor | Diagnostic | Whether the lock is connected. Turns off when the lock is offline, while it stays available so you can automate on it |

> **Offline locks**: when the lock reports itself offline, all of its other entities become `unavailable` and lock/unlock requests are rejected. They recover automatically when the lock reconnects.

### Switch Entities
| Entity | Type | Category | Description |
|--------|------|----------|-------------|
| `switch.<device_name>_led` | Switch | Config | LED indicator on/off |
| `switch.<device_name>_audio` | Switch | Config | Audio feedback on/off |
| `switch.<device_name>_secure_screen` | Switch | Config | Secure screen mode on/off |

### Service Actions

This integration uses standard Home Assistant service actions:

#### Lock Actions
| Action | Description | Example |
|--------|-------------|---------|
| `lock.lock` | Lock the door | `service: lock.lock`<br>`target: entity_id: lock.front_door_lock` |
| `lock.unlock` | Unlock the door | `service: lock.unlock`<br>`target: entity_id: lock.front_door_lock` |

#### Switch Actions
| Action | Description | Example |
|--------|-------------|---------|
| `switch.turn_on` | Enable a setting | `service: switch.turn_on`<br>`target: entity_id: switch.front_door_led` |
| `switch.turn_off` | Disable a setting | `service: switch.turn_off`<br>`target: entity_id: switch.front_door_led` |
| `switch.toggle` | Toggle a setting | `service: switch.toggle`<br>`target: entity_id: switch.front_door_audio` |

> **Note**: This integration does not provide custom service actions. All functionality uses standard Home Assistant lock and switch services.

---

## 🏠 Use Cases & Automations

### Example 1: Auto-Lock at Night

```yaml
automation:
  - alias: "Auto-lock front door at night"
    trigger:
      - platform: time
        at: "22:00:00"
    condition:
      - condition: state
        entity_id: lock.front_door_lock
        state: "unlocked"
    action:
      - service: lock.lock
        target:
          entity_id: lock.front_door_lock
      - service: notify.mobile_app
        data:
          message: "Front door has been auto-locked for the night"
```

### Example 2: Low Battery Alert

```yaml
automation:
  - alias: "Kwikset low battery alert"
    trigger:
      - platform: numeric_state
        entity_id: sensor.front_door_battery
        below: 20
    action:
      - service: notify.mobile_app
        data:
          title: "🔋 Low Battery Alert"
          message: "Front door lock battery is at {{ states('sensor.front_door_battery') }}%"
```

### Example 3: Welcome Home Unlock

```yaml
automation:
  - alias: "Unlock when arriving home"
    trigger:
      - platform: zone
        entity_id: person.john
        zone: zone.home
        event: enter
    condition:
      - condition: state
        entity_id: lock.front_door_lock
        state: "locked"
      - condition: time
        after: "06:00:00"
        before: "23:00:00"
    action:
      - service: lock.unlock
        target:
          entity_id: lock.front_door_lock
```

### Example 4: Lock Status Dashboard Card

```yaml
type: entities
title: Front Door Lock
entities:
  - entity: lock.front_door_lock
  - entity: sensor.front_door_battery
  - entity: switch.front_door_led
  - entity: switch.front_door_audio
```

### Example 5: Guest Access Notification

```yaml
automation:
  - alias: "Notify when lock state changes"
    trigger:
      - platform: state
        entity_id: lock.front_door_lock
    action:
      - service: notify.mobile_app
        data:
          title: "🔐 Lock Status Changed"
          message: >
            Front door was {{ trigger.to_state.state }} at 
            {{ now().strftime('%I:%M %p') }}
```

---

## 🔧 Troubleshooting

### Common Issues

#### "Cannot connect" error during setup

**Cause**: Network issue or Kwikset API unavailable

**Solutions**:
1. Check your internet connection
2. Verify Kwikset app works on your phone
3. Try again in a few minutes (API may be temporarily down)
4. Check Kwikset server status

#### "Invalid authentication" error

**Cause**: Incorrect credentials or expired session

**Solutions**:
1. Verify email and password are correct
2. Try logging into the Kwikset app to confirm credentials
3. Reset your Kwikset password if needed

#### MFA verification code not working

**Cause**: Code expired or incorrect MFA type

**Solutions**:
1. Ensure you're using the most recent code
2. Check the correct MFA method (SMS vs authenticator app)
3. Codes expire quickly - enter within 30 seconds

#### "No available homes" error

**Cause**: No homes configured in Kwikset account

**Solutions**:
1. Open the Kwikset app
2. Create a new Home
3. Add your locks to the Home
4. Retry the integration setup

#### Locks not appearing after setup

**Cause**: Locks not assigned to the selected home

**Solutions**:
1. Open the Kwikset app
2. Verify locks are in the selected home
3. Wait 5 minutes for dynamic discovery
4. Use the "Reconfigure" option to trigger discovery

#### Lock shows "unavailable"

**Cause**: Communication issue with Kwikset cloud

**Solutions**:
1. Check if the lock is online in the Kwikset app
2. Verify the lock has good WiFi signal
3. Check lock battery level
4. Restart the integration

#### Halo Touch Screen shows "Locking"/"Unlocking" but the lock does not move

**Cause**: Halo Touch Screen locks on firmware `02.09.00.10` accept commands from the Kwikset cloud but do not act on them. The Kwikset app still works, and nothing is logged in Home Assistant ([#124](https://github.com/explosivo22/kwikset-ha/issues/124)).

**Solutions**:
1. Open the Kwikset (or Weiser) app and update the lock to firmware `02.09.10.10` or later
2. After the update, lock/unlock from Home Assistant works again, with no integration change needed

#### Actions fail with "Failed to lock/unlock"

**Cause**: API error or lock offline

**Solutions**:
1. Try the action in the Kwikset app
2. Check lock battery level
3. Verify lock WiFi connection
4. Check Home Assistant logs for details

### Debug Logging

Enable debug logging to troubleshoot issues:

```yaml
# configuration.yaml
logger:
  default: info
  logs:
    custom_components.kwikset: debug
    aiokwikset: debug
```

### Getting Help

1. Check the [GitHub Issues](https://github.com/explosivo22/kwikset-ha/issues) for known problems
2. Review Home Assistant logs for error details
3. Use the Diagnostics feature: **Settings** → **Devices & Services** → **Kwikset** → **Download Diagnostics**
4. Open a new issue with diagnostics file attached (sensitive data is automatically redacted)

---

## 📊 Quality Scale Compliance

This integration meets the [Home Assistant Integration Quality Scale](https://developers.home-assistant.io/docs/core/integration-quality-scale) **Platinum tier**.

### Current Status: Platinum ✅

| Tier | Status | Requirements Met |
|------|--------|------------------|
| **Bronze** | ✅ Complete | 18/18 |
| **Silver** | ✅ Complete | 10/10 |
| **Gold** | ✅ Complete | 18/18 |
| **Platinum** | ✅ Complete | 3/3 |

### Key Quality Features

- **Config Flow**: Full UI-based setup with MFA support
- **Reauthentication**: Automatic token refresh with reauth flow
- **Dynamic Discovery**: Automatic detection of new/removed devices
- **Stale Device Removal**: Cleanup of devices removed from account
- **Diagnostics**: Full diagnostic data with sensitive info redaction
- **Test Coverage**: Comprehensive pytest test suite with 95%+ coverage
- **Type Safety**: Full type annotations with `py.typed` marker
- **Strict Typing**: All modules pass mypy strict type checking
- **Async Dependency**: Uses fully async `aiokwikset` library
- **Inject WebSession**: Passes Home Assistant's aiohttp session to API client
- **Error Handling**: Proper exception handling with user-friendly messages

See [INTEGRATION_QUALITY_SCALE.md](INTEGRATION_QUALITY_SCALE.md) for detailed compliance tracking.

---

## 🤝 Contributing

Contributions are welcome! Please:

1. Fork the repository
2. Create a feature branch (`git checkout -b feature/amazing-feature`)
3. Make your changes
4. Run tests (`pytest tests/`)
5. Commit your changes (`git commit -m 'Add amazing feature'`)
6. Push to the branch (`git push origin feature/amazing-feature`)
7. Open a Pull Request

### Development Setup

```bash
# Clone the repository
git clone https://github.com/explosivo22/kwikset-ha.git
cd kwikset-ha

# Install dependencies
pip install -r requirements_dev.txt

# Run tests
pytest tests/

# Run linting
ruff check custom_components/
```

---

## 💬 Support

- **Issues**: [GitHub Issues](https://github.com/explosivo22/kwikset-ha/issues)
- **Discussions**: [GitHub Discussions](https://github.com/explosivo22/kwikset-ha/discussions)
- **Buy Me a Coffee**: [Support Development](https://www.buymeacoffee.com/Explosivo22)

---

## 📄 License

This project is licensed under the Apache 2.0 License - see the [LICENSE](LICENSE) file for details.

---

## ⚠️ Disclaimer

This integration is not affiliated with, endorsed by, or connected to Kwikset or Spectrum Brands. Kwikset is a trademark of Spectrum Brands, Inc. This is an unofficial integration using an undocumented API that may change at any time