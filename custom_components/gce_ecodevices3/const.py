"""Constants for the GCE EcoDevices 3 integration."""

from typing import Final

DOMAIN: Final = "gce_ecodevices3"
DEFAULT_NAME: Final = "EcoDevices 3"
MANUFACTURER: Final = "GCE Electronics"
MODEL: Final = "EcoDevices 3"
X8R_MODEL: Final = "X-8R"
# Page of the X-8R extensions in the web interface of the EcoDevices 3.
X8R_PAGE: Final = "/object/x8r"

# Fields of Configure: the push, and the relays and inputs it tells about at once.
# Nothing of it is kept: what is set is read on the device each time.
CONF_PUSH_ID: Final = "push_id"
CONF_RELAYS: Final = "relays"
CONF_X8R_RELAYS: Final = "x8r_relays"
CONF_PULSES: Final = "pulses"
CONF_METER_PULSES: Final = "meter_pulses"
