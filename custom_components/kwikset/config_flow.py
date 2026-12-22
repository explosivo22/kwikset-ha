"""Config flow for Kwikset Smart Locks."""

from homeassistant.config_entries import ConfigFlow

from .const import DOMAIN


class KwiksetConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for a Kwikset Home."""

    VERSION = 7
    MINOR_VERSION = 1
