# Migration guide

## 0.8 → 0.9.0

0.9.0 rebuilds the integration on aiokwikset 0.9. **Upgrade in place**: don't delete the integration first. Your config entries, devices, entity IDs, automations, dashboards, long-term statistics, access code records and, for nearly everyone, your sign-in carry over. This guide lists what doesn't, and what you may need to change.

### Before you upgrade

1. Update Home Assistant to **2026.12.3** or newer. (0.8.0 needed 2026.12.0.)
2. Search your scripts and automations for the `kwikset.` actions listed under [Breaking changes](#breaking-changes), and for `kwikset_new_device`.

Then update through the Marketplace (**Settings** → **Marketplace**; it replaced HACS in Home Assistant 2026.11) and restart Home Assistant.

### What carries over

- **Each home's entry**, with its unique ID, options (`refresh_interval`) and devices.
- **Every entity ID and unique ID.** Entity keys are unchanged, so no entity is recreated and no entity ID changes. Some friendly names do (see [Breaking changes](#breaking-changes)).
- **Lock event types** `locked`, `unlocked` and `jammed`.
- **The actions and their fields**, except `delete_all_access_codes`, which is removed.
- **Access code records** (with their PINs), moved to the new storage format. 0.8's slot-0 "pending" entries are dropped: they never named a real slot.
- **Your sign-in**, for any entry 0.4.0 or later has run (entry version 5 or 6) whose stored tokens are complete. The entry is migrated to version 7 and its tokens converted, so you don't sign in again.

### Who signs in again

Home Assistant shows a repair asking you to sign in once, with MFA if your account uses it, when:

- the entry is still at **version 1–4**: created by 0.3.x or older and never run on 0.4.0 or later since, or
- the entry's stored tokens are incomplete (no email, ID token, access token or refresh token), so they can't be converted.

In both cases the old keys are removed, the migration finishes, and setup asks you to sign in. Nothing else about the entry changes.

### Breaking changes

| Change | What to do |
|---|---|
| The **"Save password" option** and silent re-login are removed, and any stored password is deleted from the entry. Tokens renew by themselves; if Kwikset ever refuses them, Home Assistant asks you to sign in. | Nothing, unless asked to sign in; then complete the repair. |
| Entries from 0.3.x or older, or whose tokens can't be converted, **sign in again** (above). | Complete the repair once. |
| **`kwikset.delete_all_access_codes` is removed.** It always failed: a lock must keep at least one access code. | Remove it from scripts. |
| **Admin only:** `create_access_code`, `edit_access_code`, `enable_access_code`, `disable_access_code`, `delete_access_code`, `invite_user`, `update_user`, `delete_user` and `set_autolock` now run only for a Home Assistant administrator. `list_access_codes` and `list_users` are unchanged. | Run them from an admin's scripts or automations. |
| **Slots are 1–250.** Edit, enable, disable and delete refuse slot 0, and every action refuses slots above 250. `create_access_code` still reads slot 0 as "the lowest free slot". | Use the code's real slot (`kwikset.list_access_codes` shows them). |
| **Access code names** must be 2–14 characters, and a new PIN may not start with `999999` or with the same 4 digits as a PIN Home Assistant already sent to that lock. These are the lock's own limits, as the Kwikset app applies them. | Shorten or lengthen the name; choose another PIN. |
| **One-time 24-hour codes need `start_date`**, also when enabling or disabling one 0.8 created (0.8 recorded only its type). | Give `start_date` in those calls, or edit the code once to record it. |
| **`create_access_code` refuses a slot that already has a record.** 0.8 overwrote the record without knowing what the lock held there. | Use `edit_access_code` for that slot. |
| **Enabling or disabling a slot with no record**, with its code given, now records it, so the Access codes sensor counts it. | Nothing. |
| **The custom "authentication expired" repair** is gone. Home Assistant's own sign-in repair replaces it. | Nothing. |
| **The lock event's method attribute is `method`**, no longer `event_type`. 0.8's `event_type` hid Home Assistant's own attribute, so `locked`/`unlocked` never showed there. `event_type` now holds `locked`, `unlocked` or `jammed`. | Read `method` for how the lock was used. |
| **The Shared users sensor** (`home_user_count`) moves from one lock's device to a new device for the home. On a lock's device it went with that lock when the lock left the home. Its entity ID stays. | Update automations or dashboards that find it by device. |
| **The `kwikset_new_device` event** is no longer fired. New locks are picked up from the home's device list without it. | Remove automations triggered by it. |
| **Entity names** are in sentence case and follow the glossary: Home user count → **Shared users**, Access Code Count → **Access codes**, Auto Lock → **Auto-lock**, and Secure Screen, Lock Event and the Last Lock … sensors lose their capitals. Entity IDs stay. | Update anything that matches a friendly name, such as a template on `name`. |
| **The lock event fires only for a lock, unlock or jam.** 0.8 fired `locked` for any history event it didn't recognise. | If an automation relied on that, trigger on the Last lock event sensor instead. |

### Deprecated: `kwikset.set_autolock`

It still works in 0.9.0 (for admins), but each call logs a warning and raises a repair. **It will be removed in 0.10.0.** Move to each lock's **Auto-lock** switch and **Auto-lock delay** select:

| Before | After |
|---|---|
| `kwikset.set_autolock` with `enabled: true`, `delay: 60` | `switch.turn_on` on `switch.<lock>_auto_lock`, then `select.select_option` with `option: "60"` on `select.<lock>_auto_lock_delay` |
| `kwikset.set_autolock` with `enabled: false` | `switch.turn_off` on `switch.<lock>_auto_lock` |

The delay can be set while auto-lock is off; the lock keeps it. After moving every call, restart Home Assistant to clear the repair.

### Other changes you'll notice

- **Live updates** now also carry the door position and the new settings, and the Shared users sensor follows changes to the home's sharing within seconds. Polling stays as in 0.8.0, and **Refresh interval** keeps its value and range (30–900 s).
- **New entities**, on each lock: **Secure mode** switch and **Auto-lock delay** select (enabled), **Double-tap** switch, **Keypad brightness** select and **Refresh lock status** button (disabled until you enable them), and a **Door** sensor on locks that report a door position.
- **The Connectivity sensor is read by polling too.** 0.8 read a key the cloud never sent over polling, so only live updates moved it.
- **New locks appear** on the next refresh of the home's device list, with no 5-minute discovery timer.
- **Setup and reauthentication** have one verification-code step, with a **Send a new code** option, in place of 0.8's choice of SMS or email.
- **Errors are clearer:** a refused command fails at once with the lock's reason, and bad input is refused before anything is sent.

### Going back to 0.8.0

0.8.0 can't read what 0.9.0 writes: entries at version 7, and the access code records in `config/.storage/kwikset_access_codes` at storage version 2. To go back, restore a backup taken before the upgrade. Otherwise delete each Kwikset entry, delete `config/.storage/kwikset_access_codes` (its records, PINs included, are lost), install 0.8.0, restart, and add each home again.

## 0.3.x → 0.4.0

### Breaking change: folder rename

The integration folder has been renamed from `kwikset-ha` to `kwikset` to match Home Assistant's domain naming conventions. HACS (now the Marketplace) cannot automatically upgrade across this rename, so a clean reinstall is required.

| Version | Folder Name |
|---------|-------------|
| 0.3.x | `custom_components/kwikset-ha/` |
| 0.4.0+ | `custom_components/kwikset/` |

---

### Migration Steps (Required)

1. **Remove the integration from Home Assistant**
   Settings → Devices & Services → Kwikset → Delete

2. **Remove via the Marketplace**
   Settings → Marketplace → Kwikset → Remove
   *(This deletes the old `kwikset-ha` folder automatically)*

3. **Restart Home Assistant**

4. **Install v0.4.0+ fresh via the Marketplace**
   [![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=explosivo22&repository=kwikset-ha&category=integration)
   *(Select version 0.4.0 or later when prompted)*

5. **Re-add the integration**
   Settings → Devices & Services → Add Integration → Kwikset
   [![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=kwikset)

6. **Update any automations** referencing old entity IDs (e.g., `lock.kwikset_ha_*` → `lock.kwikset_*`)

---

### Manual Installation (without the Marketplace)

1. Delete the old folder: `rm -rf custom_components/kwikset-ha`
2. Download the latest release from [GitHub Releases](https://github.com/explosivo22/kwikset-ha/releases)
3. Copy the `kwikset` folder into `custom_components/`
4. Restart Home Assistant
5. Re-add the integration

---

### Troubleshooting

| Issue | Solution |
|-------|----------|
| Both `kwikset-ha` and `kwikset` folders exist | Delete `custom_components/kwikset-ha` and restart |
| "Integration Not Found" error | Verify the folder is named `kwikset` (not `kwikset-ha`) and restart |
| The Marketplace shows the wrong version | Remove and re-add the custom repository in the Marketplace |
| Entities missing or unavailable | Wait 1–2 minutes for API polling, then check logs |

---

### Getting Help

- [GitHub Issues](https://github.com/explosivo22/kwikset-ha/issues)
- [GitHub Discussions](https://github.com/explosivo22/kwikset-ha/discussions)
- [Home Assistant Community Forum](https://community.home-assistant.io/)
