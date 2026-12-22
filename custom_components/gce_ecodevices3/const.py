"""Constants for the GCE EcoDevices 3 integration."""

from typing import Final

DOMAIN: Final = "gce_ecodevices3"
DEFAULT_NAME: Final = "EcoDevices 3"
MANUFACTURER: Final = "GCE Electronics"
MODEL: Final = "EcoDevices 3"
X8R_MODEL: Final = "X-8R"
# Page of the X-8R extensions in the web interface of the EcoDevices 3.
X8R_PAGE: Final = "/object/x8r"

# Options: what the push of the device tells Home Assistant at once.
CONF_PUSH_ID: Final = "push_id"
# What each push follows and what was created for it, by identifier of the push.
CONF_PUSHES: Final = "pushes"
CONF_RELAYS: Final = "relays"
CONF_X8R_RELAYS: Final = "x8r_relays"
CONF_PULSES: Final = "pulses"
CONF_METER_PULSES: Final = "meter_pulses"
# What the integration created on the device, so that it removes nothing else.
CONF_CREATED_SCENES: Final = "created_scenes"
CONF_CREATED_RULES: Final = "created_rules"
# The push as it was before the integration changed it, to put it back.
CONF_PUSH_BEFORE: Final = "push_before"
# Scenes and rules of the user, noted before the device is changed.
CONF_SNAPSHOT: Final = "snapshot"
