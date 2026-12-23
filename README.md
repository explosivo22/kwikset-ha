# Kwikset Smart Locks for Home Assistant

[![License](https://img.shields.io/github/license/explosivo22/kwikset-ha?style=for-the-badge)](https://opensource.org/licenses/Apache-2.0)
[![Marketplace](https://img.shields.io/badge/Marketplace-Custom_repository-orange.svg?style=for-the-badge)](https://www.home-assistant.io/integrations/marketplace/)
[![Validate](https://github.com/explosivo22/kwikset-ha/actions/workflows/validate.yml/badge.svg)](https://github.com/explosivo22/kwikset-ha/actions/workflows/validate.yml)
[![HA integration usage](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fanalytics.home-assistant.io%2Fcustom_integrations.json&query=%24.kwikset.total&style=for-the-badge&logo=home-assistant&label=integration%20usage&color=41BDF5)](https://analytics.home-assistant.io/custom_integrations.json)
[![Quality Scale](https://img.shields.io/badge/Quality%20Scale-Platinum-E5E4E2?style=for-the-badge)](https://developers.home-assistant.io/docs/core/integration-quality-scale)

<a href="https://www.buymeacoffee.com/Explosivo22" target="_blank"><img src="https://cdn.buymeacoffee.com/buttons/v2/default-blue.png" alt="Buy Me A Coffee" style="height: 60px !important;width: 217px !important;" ></a>

Brings the smart locks of a Kwikset or Weiser account into Home Assistant: lock and unlock them, see each lock's lock status within seconds of a change at the door, keep track of the battery, change the lock's settings, and manage access codes and the people a home is shared with. It talks to the Kwikset cloud through [aiokwikset](https://github.com/explosivo22/aiokwikset), the same service the official apps use.

> **Upgrading from 0.8?** 0.9.0 is a rewrite. Entity IDs, automations and your sign-in carry over, but some things changed. Read [MIGRATION.md](MIGRATION.md) first.

## Contents

- [Requirements](#requirements)
- [Supported locks](#supported-locks)
- [Installation](#installation)
- [Configuration](#configuration)
- [Entities](#entities)
- [Actions](#actions)
- [How data updates](#how-data-updates)
- [Examples](#examples)
- [Known limitations](#known-limitations)
- [Troubleshooting](#troubleshooting)
- [Removal](#removal)
- [Contributing](#contributing)

## Requirements

- **Home Assistant 2026.12.3** or newer.
- **A Kwikset or Weiser account** with at least one home in the app, created by you or shared with you. Locks that are not in a home don't appear. Weiser (Canada) accounts sign in with the same email and password as the Weiser app; there is no region or brand to choose.
- **A Home Assistant administrator user** to run the actions that change locks, access codes or shared users (see [Actions](#actions)).

> Kwikset publishes no official API. The cloud can change without notice and break the integration until it is updated.

## Supported locks

Any lock the Kwikset or Weiser app controls through the cloud: Wi-Fi locks directly, Bluetooth locks through a Wi-Fi bridge. Reported working:

- Kwikset Halo Touch (Wi-Fi, fingerprint)
- Kwikset Halo (Wi-Fi)
- Kwikset Aura (Bluetooth, through a Wi-Fi bridge)

Not every lock reports every feature. For a feature a lock doesn't report, the door sensor is not created, a switch shows off, and other entities show `unknown`.

## Installation

### Marketplace (recommended)

[![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=explosivo22&repository=kwikset-ha&category=integration)

Home Assistant's Marketplace (it replaced HACS in Home Assistant 2026.11) installs custom repositories like this one.

1. Select the button above, or go to **Settings** → **Marketplace** → **Add from link**, enter `https://github.com/explosivo22/kwikset-ha` and select **Add**. If it asks for a type, choose **Integration**.
2. Download **Kwikset Smart Locks**.
3. Restart Home Assistant.

### Manual

1. Download the latest release from [GitHub Releases](https://github.com/explosivo22/kwikset-ha/releases).
2. Copy its `custom_components/kwikset` folder into your Home Assistant `config/custom_components/` folder.
3. Restart Home Assistant.

A manual install gets no update notices; watch the repository's releases instead.

## Configuration

### Adding a home

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=kwikset)

Go to **Settings** → **Devices & services** → **Add integration** and choose **Kwikset Smart Locks**. Setup asks for:

| Field | Description |
|---|---|
| **Email** | The email address of your Kwikset or Weiser account. |
| **Password** | The account's password. It is used to sign in and then discarded: Home Assistant keeps only the sign-in tokens, which it renews by itself. |
| **Verification code** | Asked for only when the account uses multi-factor authentication. Kwikset sends it by text message or email; tick **Send a new code** to get another one. |
| **Home** | The home to add. Each home is its own entry, so to add a second home, add the integration again. Homes already added are not offered. |

Each lock in the home becomes a device. The home itself is a device too, holding the shared user count.

### Options

**Settings** → **Devices & services** → **Kwikset Smart Locks** → **Configure**:

| Option | Default | Range | Description |
|---|---|---|---|
| **Refresh interval** | 30 s | 30–900 s | How often to ask the cloud for updates **while live updates are reconnecting**. While they are connected, the integration polls every 15 minutes whatever this says. See [How data updates](#how-data-updates). |

Changing it reloads the entry.

### Signing in again, or with another account

- **Reauthentication:** if Kwikset stops accepting the saved sign-in, Home Assistant shows a repair asking you to sign in again. Any account with access to the home works.
- **Reconfigure:** the entry's menu → **Reconfigure** signs in with this or another account that has access to the same home.

## Entities

Entity IDs below assume a lock named "Front Door" and a home named "Home". An install upgraded from 0.8 keeps the entity IDs it already had.

### On each lock

| Entity | Example ID | Enabled | Category | Description |
|---|---|---|---|---|
| Lock | `lock.front_door` | yes | | Locks and unlocks. Shows locking and unlocking while a command runs, and jammed when the lock reports a jam. |
| Lock event | `event.front_door_lock_event` | yes | diagnostic | Fires `locked`, `unlocked` or `jammed` for each lock event, with attributes `user` (who did it, see below), `method` (how the lock was used, as the cloud names it), `method_short` (`manual`, `keypad`, `app` or `unknown`, as the Kwikset app shortens it), `timestamp`, `event_category` and `device_name`. |
| Door | `binary_sensor.front_door_door` | yes | | Open or closed. Created only for locks that report a door position. |
| Connectivity | `binary_sensor.front_door_connectivity` | yes | diagnostic | Whether the lock is online. Stays available when the lock is offline, so it can show why the others are not. |
| Battery | `sensor.front_door_battery` | yes | diagnostic | Battery level in %. |
| Last lock event | `sensor.front_door_last_lock_event` | yes | diagnostic | The latest event as text, such as `Locked by Alex via Keypad`. |
| Last lock user | `sensor.front_door_last_lock_user` | no | diagnostic | Who did it. |
| Last lock method | `sensor.front_door_last_lock_method` | no | diagnostic | How it was done. |
| Last lock category | `sensor.front_door_last_lock_category` | no | diagnostic | The cloud's category for the event. |
| Access codes | `sensor.front_door_access_codes` | yes | diagnostic | How many access codes the integration has a record of on this lock. Its `access_codes` attribute lists their slot, name, source, whether each is enabled, and its schedule type; never the PIN. |
| LED | `switch.front_door_led` | yes | config | The status light. |
| Audio | `switch.front_door_audio` | yes | config | Keypad sounds. |
| Auto-lock | `switch.front_door_auto_lock` | yes | config | Whether the lock locks itself after the auto-lock delay. |
| Secure mode | `switch.front_door_secure_mode` | yes | config | The lock's secure mode. |
| Secure screen | `switch.front_door_secure_screen` | no | config | The lock's secure screen setting. |
| Double-tap | `switch.front_door_double_tap` | no | config | The lock's double-tap setting. |
| Auto-lock delay | `select.front_door_auto_lock_delay` | yes | config | 15 s, 30 s, 1, 3, 5, 10 or 25 minutes. Can be changed while auto-lock is off: the lock keeps the delay for when auto-lock is turned on. Refused if the lock hasn't reported whether auto-lock is on. |
| Keypad brightness | `select.front_door_keypad_brightness` | no | config | Dim, normal or bright. |
| Refresh lock status | `button.front_door_refresh_lock_status` | no | config | Asks the lock to report its status now. Kwikset allows this once per 15 minutes per lock; a press within that time is refused with a message saying so. |

A switch whose setting the lock didn't report shows off, never on.

When the cloud reports a lock offline, all its entities except Connectivity become unavailable, and Home Assistant skips commands to them. They come back by themselves when it reconnects.

Entities that start disabled can be turned on under the entity's settings → **Enabled**.

**Who did it.** The `user` of a lock event is the name the Kwikset app shows under it: the access code's name for a keypad unlock, or a jam once a code was entered (such as `Anthony` or `Dog walker`), the account's name for a lock or unlock from the app, and none (`null`) for a lock at the door (key, turn piece, or the keypad's lock button). The same name is in the last lock event and last lock user sensors.

### On the home

| Entity | Example ID | Enabled | Category | Description |
|---|---|---|---|---|
| Shared users | `sensor.home_shared_users` | yes | diagnostic | How many people the home is shared with. |

## Actions

Besides the standard `lock.*`, `switch.*`, `select.*` and `button.press` actions on the entities above, the integration adds these. The ones marked **admin** run only for a Home Assistant administrator.

### Access codes

Kwikset never sends a PIN back, so the integration keeps its own **record** of each access code: slot, name, PIN, schedule and whether it is enabled. Codes created in the Kwikset app are recorded too, as soon as the lock reports them, but without their PIN. Each action takes the lock as `device_id`.

The integration sees only the codes the Kwikset cloud knows about. Some locks also hold codes the cloud doesn't have, such as codes added at the keypad: the app shows these only after a Bluetooth sync (*Sync via Bluetooth to display Access Codes stored locally on the lock*). Home Assistant has no Bluetooth connection to the lock, so it can't show, count or change these codes, and their slots look free to it.

| Action | Admin | Description |
|---|---|---|
| `kwikset.create_access_code` | admin | Stores a new code. Fields: `code` (4–8 digits, not starting with `999999`), `name` (2–14 characters; an emoji counts as two), `schedule_type`, optional `slot` (1–250; leave it out or give 0 for the lowest free slot), and the schedule fields below. Refuses a slot that already has a record, and a PIN that starts with the same 4 digits as one Home Assistant sent to the lock. Returns the slot. |
| `kwikset.edit_access_code` | admin | Replaces the PIN, name and schedule of the code in `slot`, and turns it on. |
| `kwikset.enable_access_code` | admin | Turns on the code in `slot`, sending its recorded PIN, name and schedule unless the call gives them. A code with no PIN on record (one made in the app) needs `code`. |
| `kwikset.disable_access_code` | admin | Turns off the code in `slot` without deleting it; same fields as enable. |
| `kwikset.delete_access_code` | admin | Deletes the code in `slot`. A lock always keeps at least one code, so deleting the last one is refused; a new code the lock hasn't confirmed yet doesn't count. |
| `kwikset.list_access_codes` | | Returns the recorded codes (`slot`, `name`, `source`, `enabled`, `schedule_type`, `created_at`, `last_updated`) and `total`, without PINs. |

`schedule_type` is one of:

| Value | Works | Needs |
|---|---|---|
| `all_day` | always | |
| `date_range` | from `start_date` `start_time` to `end_date` `end_time` | `start_date`, `end_date` |
| `weekly` | between `start_time` and `end_time` on `days_of_week` | `days_of_week` |
| `one_time_unlimited` | once, at any time | |
| `one_time_24_hour` | once, within 24 hours of `start_date` `start_time` | `start_date` |

Times default to 00:00 and 23:59. The lock may store a new code in a different slot from the one asked for; the record then moves with it, so `list_access_codes` always shows where a code is.

An action's success means Kwikset accepted the change, not that the lock applied it. When the lock reports that it couldn't (it was out of reach, for example), a warning is logged: a code it never stored is dropped from the records, so create it again, and a code it failed to delete is recorded again, without its PIN.

### Shared users

Each action takes the home as `config_entry_id`, and the person by the `email` of their Kwikset account.

| Action | Admin | Description |
|---|---|---|
| `kwikset.invite_user` | admin | Shares the home. Fields: `email`, `nickname`, `access_level` (`admin` or `member`), `allowed_devices` (the locks a member may use; ignored for an admin), and an optional access time for a member: `access_time_type` `date_range` (`start_date`, `end_date`) or `weekly` (`start_time`, `end_time`, `days`). No access time means any time. |
| `kwikset.update_user` | admin | Changes a shared user's access level, locks and, if given, access time. |
| `kwikset.delete_user` | admin | Stops sharing the home with them. |
| `kwikset.list_users` | | Returns `users` and `total`. Each user has `name`, `email`, `access_level`, `state` (`enabled`, `pending` once invited but not yet accepted, or `disabled`), `allowed_devices` (the lock devices, as `invite_user` takes them) and `access_time_type` (`date_range`, `weekly`, or empty for any time). |

### Lock history

| Action | Admin | Description |
|---|---|---|
| `kwikset.get_history` | | Returns a lock's latest events as the Kwikset app lists them, newest first. Fields: `device_id` (the lock) and optional `count` (1–200, default 20). Returns `events`, each with `event` (such as `Locked`, `Unlocked` or `Jammed`), `method`, `method_short`, `user`, `timestamp` (ISO 8601, UTC) and `category`. |

It reads Kwikset each time, so it shows what happened before Home Assistant started too; the lock event entity only fires for what happens after. See [Show a lock's history on a dashboard](#show-a-locks-history-on-a-dashboard).

### Deprecated: `kwikset.set_autolock`

**admin.** Turns auto-lock on or off on a lock (`device_id`, `enabled`, optional `delay` in seconds). It still works in 0.9.0, but each call logs a warning and raises a repair. **It will be removed in 0.10.0.** Use the lock's **Auto-lock** switch and **Auto-lock delay** select instead:

```yaml
actions:
  - action: switch.turn_on
    target:
      entity_id: switch.front_door_auto_lock
  - action: select.select_option
    target:
      entity_id: select.front_door_auto_lock_delay
    data:
      option: "60"
```

### Errors

Bad input or a request the integration can't send (a missing schedule date, a name that is too long, a slot with no record, a refresh pressed too soon, a delay for a lock that hasn't reported whether auto-lock is on) is refused with a message before anything is sent. A command the cloud or the lock refuses fails with the reason it gave. Nothing is retried, since a command that may have reached the lock must not be sent twice.

## How data updates

The integration is **push first, polling as backup**.

- **Live updates.** The integration keeps a live connection to the Kwikset cloud. A lock or unlock at the door, on the keypad or in the app shows in Home Assistant within seconds, and so do changes to the lock's settings, battery level, door position and connectivity. So do changes to who the home is shared with.
- **Polling as backup.** While live updates are connected, the integration also polls every 15 minutes, to catch anything missed. While they are reconnecting, it polls at your **Refresh interval** (default 30 s), and it refreshes once as soon as they are back.
- **Lock history** (the lock event entity and the last lock sensors) is read at startup, on each poll, and shortly after a live update changes a lock's lock status. It holds the latest 10 events. Kwikset sometimes lists an event a second out of order; each still fires once. `kwikset.get_history` reads up to 200 when called.
- **Commands.** After lock or unlock, the lock shows the expected status at once. If no live update confirms it within 30 seconds, the integration asks the cloud once more.
- **New and removed locks.** A lock added to the home in the app appears with its entities without a restart. A lock removed from the home is removed from Home Assistant; one that lingers can be deleted from its device page.
- **Sign-in.** Tokens renew by themselves. If Kwikset refuses them, Home Assistant asks you to sign in again.

## Examples

### Lock up at night

```yaml
automation:
  - alias: "Lock the front door at night"
    triggers:
      - trigger: time
        at: "22:00:00"
    conditions:
      - condition: state
        entity_id: lock.front_door
        state: "unlocked"
    actions:
      - action: lock.lock
        target:
          entity_id: lock.front_door
```

### Know who came in

```yaml
automation:
  - alias: "Tell me who unlocked the front door"
    triggers:
      - trigger: state
        entity_id: event.front_door_lock_event
        not_from: [unavailable, unknown]
    conditions:
      - condition: state
        entity_id: event.front_door_lock_event
        attribute: event_type
        state: "unlocked"
    actions:
      - action: notify.mobile_app_phone
        data:
          message: >
            Front door unlocked by {{ state_attr('event.front_door_lock_event', 'user') }}
            ({{ state_attr('event.front_door_lock_event', 'method') }})
```

### Welcome a particular person home

The lock event's `user` is the access code's name for a keypad unlock, so an automation can act on who came in. Name codes in `kwikset.create_access_code` or the Kwikset app the way you want to match them.

```yaml
automation:
  - alias: "Anthony is home"
    triggers:
      - trigger: state
        entity_id: event.front_door_lock_event
        not_from: [unavailable, unknown]
    conditions:
      - condition: state
        entity_id: event.front_door_lock_event
        attribute: event_type
        state: "unlocked"
      - condition: state
        entity_id: event.front_door_lock_event
        attribute: user
        state: "Anthony"
    actions:
      - action: scene.turn_on
        target:
          entity_id: scene.welcome_home
```

### More ideas for automations

Each lock event carries `event_type`, `user`, `method_short` and `timestamp`, so an automation triggered by `event.front_door_lock_event` can tell apart:

- **Who:** disarm the alarm only for the household's codes, or notify when a visitor's or a cleaner's code is used. Count a dog walker's visits with a counter helper.
- **How:** notify when the door is unlocked from the app (`method_short: app`) while nobody is home, or by key or turn piece (`manual`) at night.
- **When:** warn when a weekday code is used at the weekend, or when the door is unlocked at an unusual hour.
- **Leaving:** a lock from the keypad's lock button or by hand (`keypad` or `manual` with no `user`) can start the "leaving home" routine: lights off, thermostat down.
- **Problems:** `jammed` fires with the method that jammed it; pair it with the lock's jammed state and the battery sensor, as below.
- **Something new:** notify on `method_short: unknown`, a method Kwikset hasn't been seen to send.

### Warn about a jam or a dead battery

```yaml
automation:
  - alias: "Front door needs attention"
    triggers:
      - trigger: state
        entity_id: lock.front_door
        to: "jammed"
      - trigger: numeric_state
        entity_id: sensor.front_door_battery
        below: 20
      - trigger: state
        entity_id: binary_sensor.front_door_connectivity
        to: "off"
        for: "00:10:00"
    actions:
      - action: notify.mobile_app_phone
        data:
          message: "The front door lock needs attention: {{ trigger.to_state.name }} is {{ trigger.to_state.state }}"
```

### Show a lock's history on a dashboard

A trigger-based template sensor can call `kwikset.get_history` after each lock event and hourly, and keep the events in an attribute:

```yaml
template:
  - triggers:
      - trigger: state
        entity_id: event.front_door_lock_event
      - trigger: time_pattern
        hours: /1
      - trigger: homeassistant
        event: start
    actions:
      - action: kwikset.get_history
        data:
          device_id: 0123456789abcdef0123456789abcdef
          count: 20
        response_variable: history
    sensor:
      - name: Front door history
        unique_id: front_door_history
        state: "{{ history.events | count }}"
        attributes:
          events: "{{ history.events }}"
```

A Markdown card then lists them as the app does:

```yaml
type: markdown
title: Front door
content: |
  {% for e in state_attr('sensor.front_door_history', 'events') or [] %}
  - {{ as_timestamp(e.timestamp, 0) | timestamp_custom('%a %d %b %H:%M') if e.timestamp else 'Unknown time' }}
  **{{ e.method_short | title }}: {{ e.event }}**{{ ' · ' ~ e.user if e.user else '' }}
  {% endfor %}
```

Keep `count` modest: Home Assistant stores attributes with each state, and drops ones above 16 KB from the recorder.

### A code for the dog walker on weekdays

```yaml
action: kwikset.create_access_code
data:
  device_id: 0123456789abcdef0123456789abcdef
  code: "482913"
  name: "Dog walker"
  schedule_type: weekly
  start_time: "11:00"
  end_time: "14:00"
  days_of_week: [monday, tuesday, wednesday, thursday, friday]
response_variable: created
```

Pick the lock in the action editor's device field to fill in `device_id`. Turn the code off for a holiday with `kwikset.disable_access_code` and the slot `created.slot`, and back on with `kwikset.enable_access_code`.

### A visitor for one weekend

```yaml
action: kwikset.invite_user
data:
  config_entry_id: 01JABCDEFGHJKMNPQRSTVWXYZ0
  email: visitor@example.com
  nickname: "Sam"
  access_level: member
  allowed_devices: [0123456789abcdef0123456789abcdef]
  access_time_type: date_range
  start_date: "2027-01-08"
  end_date: "2027-01-10"
```

## Known limitations

- **Cloud only.** Every command and update goes through the Kwikset cloud; there is no local or Bluetooth control. Without internet, or when the cloud is down, the locks can't be reached from Home Assistant.
- **Unofficial API.** Kwikset may change it at any time.
- **Codes stored only on the lock aren't seen.** The app reads them over Bluetooth; Home Assistant can't. They are missing from the **Access codes** sensor and `kwikset.list_access_codes`, and the lock may refuse a new code whose slot or PIN one of them already uses.
- **PINs can't be read back.** The integration knows a PIN only if Home Assistant set it. Codes made in the app are listed and counted, but enabling or disabling one needs its PIN once. Codes changed in the app after Home Assistant recorded them keep the old details in the record.
- **Access code rules are the lock's:** slots 1–250, names of 2–14 characters, PINs of 4–8 digits not starting with `999999` and not sharing their first 4 digits with another code, and at least one code on each lock. Only PINs Home Assistant sent can be checked; the lock may still refuse one that matches a code made in the app.
- **Refresh lock status** works once per 15 minutes per lock; Kwikset sets that limit.
- **Auto-lock delay** may show `unknown` while auto-lock is off on a lock that never had a delay set; turning auto-lock on sets 30 s. It can't be changed while the lock hasn't reported whether auto-lock is on.
- **Door sensor** exists only for locks that report a door position.
- **One home per entry.** Add the integration once for each home.
- **Garage doors** in the Kwikset app are not supported.
- **Offline detection** relies on the cloud's report of the lock's connectivity.

## Troubleshooting

### "Could not reach the Kwikset cloud" during setup

Check Home Assistant's internet connection and that the Kwikset app works, then try again. If it keeps happening, the cloud may be down.

### "The email or password is wrong"

Sign in to the Kwikset (or Weiser) app with the same details to confirm them, and reset the password there if needed.

A Weiser account that has only ever signed in to the Weiser app may be refused even with the right details ([#128](https://github.com/explosivo22/kwikset-ha/issues/128)). Sign in once to the **Kwikset** app with the same email and password, then try again.

### The verification code is refused

Codes expire quickly. Enter the latest one, or tick **Send a new code**.

### "The Kwikset cloud returned an unexpected error"

The cloud answered with something the integration didn't expect. Try again later; if it persists, turn on debug logging (below) and open an issue.

### "This home is already added"

The home you chose already has an entry. Use that entry, or its **Reconfigure** to change the account.

### "This account has no access to the home of this entry"

During reauthentication or reconfigure you signed in with an account the home isn't shared with. Sign in with the owner's account or one the home is shared with.

### "Every home in this account is already added"

Each home can be added once. To add a different home, create it in the app or ask its owner to share it with you.

### Home Assistant asks me to sign in again

Kwikset stopped accepting the saved tokens, or the entry is an old one whose tokens 0.9 can't carry over (see [MIGRATION.md](MIGRATION.md)). Open the repair or the entry's **Reconfigure** and sign in.

### A lock is unavailable

The cloud reports it offline, or can't be reached. Look at its **Connectivity** sensor, then at the lock in the app: Wi-Fi signal, bridge, batteries. It comes back by itself when it reconnects.

### An access code or shared user action is refused as unauthorized

The actions that change locks, codes or users run only for Home Assistant administrators. Run them from an admin user's script or automation.

### An action says the code needs a start date, or a slot has no record

A one-time 24-hour code needs `start_date`, including when enabling or disabling one 0.8 created. A slot with no record (a code made in the app before it was ever reported) needs `code` with enable or disable. Use `kwikset.list_access_codes` to see what is recorded.

### An access code the app shows is missing in Home Assistant

The code is stored only on the lock, and the app found it over a Bluetooth sync. Home Assistant reaches the lock only through the cloud, so it can't see that code (see [Known limitations](#known-limitations)). Manage it in the app, or delete it there and create it again with `kwikset.create_access_code`.

### Refresh lock status says "try again later"

Kwikset allows one request per lock every 15 minutes.

### Halo Touch shows locking or unlocking but the lock doesn't move

Halo Touch locks on firmware `02.09.00.10` accept commands from the cloud but don't act on them ([#124](https://github.com/explosivo22/kwikset-ha/issues/124)). Update the lock to `02.09.10.10` or later in the app.

### Google Assistant asks for a PIN to unlock

Google asks for a PIN before it unlocks any lock ([#110](https://github.com/explosivo22/kwikset-ha/issues/110)). It is the PIN you set for Google in Home Assistant, not one of the lock's access codes:

- **Home Assistant Cloud:** Settings → Voice assistants → Google Assistant → **Secure devices PIN**.
- **Google Assistant set up in YAML:** add `secure_devices_pin` to the `google_assistant:` configuration and restart Home Assistant:

  ```yaml
  google_assistant:
    # your existing settings
    secure_devices_pin: "1234"
  ```

### A repair says `kwikset.set_autolock` is deprecated

Move your scripts and automations to the Auto-lock switch and Auto-lock delay select ([example](#deprecated-kwiksetset_autolock)), then restart Home Assistant to clear it.

### Debug logs and diagnostics

Turn on debug logging from the entry's menu → **Enable debug logging**, or in `configuration.yaml`:

```yaml
logger:
  logs:
    custom_components.kwikset: debug
    aiokwikset: debug
```

**Download diagnostics** from the entry's menu. Tokens, email addresses, names, PINs, serial numbers and IDs are removed from the file. Attach it to a [GitHub issue](https://github.com/explosivo22/kwikset-ha/issues).

## Removal

1. **Settings** → **Devices & services** → **Kwikset Smart Locks** → the entry's menu → **Delete**. Repeat for each home. This removes the devices and entities; the locks, their codes and the Kwikset account are untouched. The access code records, PINs included, stay in `config/.storage/kwikset_access_codes` so they are there if the home is added again; delete that file after uninstalling if you don't want them kept.
2. To uninstall: in **Settings** → **Marketplace**, open **Kwikset Smart Locks** → menu → **Remove**, or for a manual install delete `config/custom_components/kwikset`.
3. Restart Home Assistant.

## Contributing

Contributions are welcome. Read [CODING_STANDARDS.md](CODING_STANDARDS.md) and [GLOSSARY.md](GLOSSARY.md) first.

```bash
git clone https://github.com/explosivo22/kwikset-ha.git
cd kwikset-ha
script/setup.sh   # create .venv with what CI installs
script/gate.sh    # ruff, ruff format, mypy --strict, pytest with coverage
```

## Support

- [GitHub Issues](https://github.com/explosivo22/kwikset-ha/issues)
- [GitHub Discussions](https://github.com/explosivo22/kwikset-ha/discussions)
- [Buy Me a Coffee](https://www.buymeacoffee.com/Explosivo22)

## License

Apache 2.0. See [LICENSE](LICENSE).

This integration is not affiliated with, endorsed by or connected to Kwikset or Spectrum Brands. Kwikset is a trademark of Spectrum Brands, Inc.
