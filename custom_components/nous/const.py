"""Constants for the NOUS (local) integration. Device facts: docs/devices/a1-socket.md (A1), docs/devices/p4-bulb.md (P4)."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "nous"

CONF_DEVICE_ID: Final = "device_id"
CONF_LOCAL_KEY: Final = "local_key"
CONF_PROTOCOL_VERSION: Final = "protocol_version"
CONF_DEVICE_TYPE: Final = "device_type"  # devices.DeviceType; missing in entries made for the socket

DEFAULT_PORT: Final = 6668
DEFAULT_PROTOCOL_VERSION: Final = "3.3"
PROTOCOL_VERSIONS: Final = ("3.1", "3.2", "3.3", "3.4", "3.5")

# A1 socket data points (thing model + experiments).
DP_RELAY: Final = "1"  # switch_on, bool, rw
DP_COUNTDOWN: Final = "2"  # countdown, s, rw (not exposed in v1, see E21)
DP_ENERGY: Final = "3"  # add_ele, kWh scale 3, cloud-only in practice (E11), not used
DP_CURRENT: Final = "4"  # cur_current, mA, derived ⌊P/V⌋ by firmware (E9)
DP_POWER: Final = "5"  # cur_power, W scale 1
DP_VOLTAGE: Final = "6"  # cur_voltage, V scale 1
DP_OVER_CURRENT: Final = "7"  # over_current_alarm, bool

# P4 bulb data points (docs/devices/p4-bulb.md; numbering confirmed against the cloud, meaning by the app sequence).
DP_LIGHT_ON: Final = "20"  # switch_led, bool
DP_LIGHT_MODE: Final = "21"  # work_mode: white / colour / scene / music
DP_BRIGHTNESS: Final = "22"  # bright_value_v2, 10-1000, white mode only (E31)
DP_COLOR_TEMP: Final = "23"  # temp_value_v2, 0 = warm ... 1000 = cold (E32)
DP_COLOUR: Final = "24"  # colour_data_v2, "hhhhssssvvvv" hex: h 0-360, s 0-1000, v 0-1000 (E31)
MODE_WHITE: Final = "white"
MODE_COLOUR: Final = "colour"
BULB_MIN_KELVIN: Final = 2700  # product specification (user); the bulb doesn't report it (E32)
BULB_MAX_KELVIN: Final = 6500
BULB_LEVEL_MIN: Final = 10  # lowest brightness / colour value written: never "on but dark" (E31)
BULB_LEVEL_MAX: Final = 1000

# Divisors are hard-coded on purpose: the standard cloud spec says scale 0, which is wrong (E13).
SCALE_CURRENT: Final = 1
SCALE_POWER: Final = 10
SCALE_VOLTAGE: Final = 10

# Connection timing.
SOCKET_TIMEOUT_S: Final = 5.0
HEARTBEAT_S: Final = 10.0
STATUS_REFRESH_S: Final = 60.0
WATCHDOG_S: Final = 3 * HEARTBEAT_S  # no frame for this long → verify with status(), reconnect if it fails (E7)
BACKOFF_INITIAL_S: Final = 5.0
BACKOFF_MAX_S: Final = 60.0
RECEIVE_TIMEOUT_S: Final = 0.5  # short receive wait so queued commands go out promptly
COMMAND_TIMEOUT_S: Final = 3.0  # a command not sent by then is failed, never sent late (E17)
CONFIRM_TIMEOUT_S: Final = 5.0  # no relay confirmation by then → full status resync (E18)
BUSY_ISSUE_AFTER_S: Final = 600.0  # repair issue when another client holds the slot this long (E1)

# Energy integration (E11).
ENERGY_MAX_GAP_S: Final = 120.0
