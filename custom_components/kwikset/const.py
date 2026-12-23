"""Constants shared by the Kwikset modules."""

from typing import Final

from aiokwikset import AutoLockDelay

DOMAIN: Final = "kwikset"

# Names Home Assistant in the source of lock commands; aiokwikset sends 8 characters
CLIENT_DEVICE_NAME: Final = "HomeAsst"

# Config entry data keys. The Home ID key keeps its 0.8 name, so entries carry over.
CONF_HOME_ID: Final = "conf_home_id"
CONF_TOKENS: Final = "tokens"

# Config entry options: how often to poll, in seconds, while live updates reconnect.
# The key and its limits are 0.8's, so options carry over.
CONF_REFRESH_INTERVAL: Final = "refresh_interval"
DEFAULT_REFRESH_INTERVAL: Final = 30
MIN_REFRESH_INTERVAL: Final = 30
MAX_REFRESH_INTERVAL: Final = 900

# The app's Access code Slots (aiokwikset refuses any other)
FIRST_SLOT: Final = 1
LAST_SLOT: Final = 250

# The auto-lock delays the app's picker offers, in seconds: the only ones the cloud
# takes with auto-lock on. The library keeps its own copy private
# (aiokwikset/api/commands.py)
PICKER_DELAYS: Final = tuple(
    int(delay) for delay in AutoLockDelay if delay is not AutoLockDelay.UNKNOWN
)
