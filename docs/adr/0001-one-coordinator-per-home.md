# One coordinator per Home, not per Lock

Each config entry has a single `DataUpdateCoordinator` for its Home. `homes.get_devices(home_id)` returns every Lock and its lock status in one call, and live updates arrive on one subscription for the whole account. Home Assistant's "Fetching data" guide recommends one coordinated poll when one endpoint serves every entity, and its `dynamic-devices` rule finds new Locks by comparing the coordinator's device IDs on each update. Data that comes per Lock (details, history) is fetched inside the same refresh and keyed by device ID.

## Considered Options

- **One coordinator per Lock (0.8.x).** Dropped. It needed a shared homes_v2 cache so N coordinators didn't make N identical home calls, a 5-minute discovery timer and a `kwikset_new_device` bus event to add Locks, and per-Lock reauth and failure logging that had to be de-duplicated by hand.
