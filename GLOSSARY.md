# Kwikset Smart Locks for Home Assistant

The Home Assistant integration that brings a Kwikset or Weiser account's locks into Home Assistant. Terms about the cloud itself (token set, MFA challenge, device command, sync token, message, ...) are defined in [aiokwikset's glossary](https://github.com/explosivo22/aiokwikset/blob/main/GLOSSARY.md) and mean the same here; this file defines only what this integration adds or narrows.

## Language

**Home**:
One home in the Kwikset account, and the scope of one config entry: its locks, its **Shared users** and its settings. Adding two homes means adding the integration twice.
_Avoid_: Account, location, site

**Lock**:
A lock in a **Home**, shown in Home Assistant as one device with its entities.
_Avoid_: Device (when only locks are meant), unit

**Lock status**:
The bolt's state as the official app shows it: locked, unlocked, jammed or unknown.
_Avoid_: Door status, lock state, status

**Shared user**:
Someone the home's owner has invited to the **Home**, with an access level and a state.
_Avoid_: Home user, guest, member (a member is one access level)

**Access code**:
A PIN stored on a **Lock** that opens it from the keypad, optionally limited by a schedule.
_Avoid_: Passcode, user code, PIN

**Access code record**:
The integration's own record of one **Access code** on a **Lock**: its **Slot**, name, schedule, whether it is enabled, and whether Home Assistant or the app created it. It exists because the cloud never returns a PIN or its settings.
_Avoid_: Tracked code, cache, access code store

**Slot**:
The numbered position (1 to 250) on a **Lock** where one **Access code** is stored.
_Avoid_: Index, position
