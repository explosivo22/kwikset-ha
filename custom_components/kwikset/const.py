"""Constants shared by the Kwikset modules."""

from typing import Final

DOMAIN: Final = "kwikset"

# Config entry data keys. The Home ID key keeps its 0.8 name, so entries carry over.
CONF_HOME_ID: Final = "conf_home_id"
CONF_TOKENS: Final = "tokens"

# Config entry options: how often to poll, in seconds, while live updates reconnect.
# The key and its limits are 0.8's, so options carry over.
CONF_REFRESH_INTERVAL: Final = "refresh_interval"
DEFAULT_REFRESH_INTERVAL: Final = 30
MIN_REFRESH_INTERVAL: Final = 30
MAX_REFRESH_INTERVAL: Final = 900
