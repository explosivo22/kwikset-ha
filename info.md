# Kwikset Smart Locks for Home Assistant

[![License](https://img.shields.io/github/license/explosivo22/kwikset-ha?style=for-the-badge)](https://opensource.org/licenses/Apache-2.0)
[![Marketplace](https://img.shields.io/badge/Marketplace-Custom_repository-orange.svg?style=for-the-badge)](https://www.home-assistant.io/integrations/marketplace/)

Brings the smart locks of a Kwikset or Weiser account into Home Assistant, through the Kwikset cloud. Lock status shows within seconds of a change at the door, on the keypad or in the app.

> **Upgrading from 0.8?** 0.9.0 is a rewrite. Entity IDs, automations and, for nearly everyone, your sign-in carry over, but some things changed. Read the [migration guide](https://github.com/explosivo22/kwikset-ha/blob/main/MIGRATION.md) before you upgrade.

## Features

- **Lock and unlock**, with jam detection and a lock event entity that says who did it and how
- **Battery, connectivity and door** sensors, and the last lock event, user, method and category
- **Settings:** LED, audio, auto-lock and its delay, secure mode, secure screen, double-tap and keypad brightness
- **Refresh lock status** button, to ask a lock to report now
- **Access codes:** create, edit, enable, disable, delete and list them, with schedules
- **Shared users:** invite, update, remove and list the people a home is shared with
- **Several homes**, each added as its own entry; new and removed locks are picked up by themselves

## Requirements

- Home Assistant **2026.12.3** or newer
- A Kwikset or Weiser account with a home in the app, created by you or shared with you. Locks that are not in a home don't appear.

Kwikset publishes no official API, so a change on its side can break the integration until it is updated.

## Setup

After installing, restart Home Assistant, then go to **Settings** → **Devices & services** → **Add integration** → **Kwikset Smart Locks**. Sign in, enter the verification code if asked, and choose a home.

Every entity, action, option and known limitation is described in the [README](https://github.com/explosivo22/kwikset-ha#readme).
