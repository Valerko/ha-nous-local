"""Pure helpers for the NOUS local protocol (Tuya 3.3). No Home Assistant imports, no device state.

Edge-case IDs (E1, E2, ...) refer to docs/edge-cases.md.
"""

from __future__ import annotations

import errno
import socket
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any

from .const import (
    BULB_LEVEL_MAX,
    BULB_LEVEL_MIN,
    BULB_MAX_KELVIN,
    BULB_MIN_KELVIN,
    DP_BRIGHTNESS,
    DP_COLOR_TEMP,
    DP_COLOUR,
    DP_CURRENT,
    DP_LIGHT_MODE,
    DP_LIGHT_ON,
    DP_OVER_CURRENT,
    DP_POWER,
    DP_RELAY,
    DP_VOLTAGE,
    ENERGY_MAX_GAP_S,
    MODE_COLOUR,
    MODE_WHITE,
    SCALE_CURRENT,
    SCALE_POWER,
    SCALE_VOLTAGE,
)

# TinyTuya error codes seen with this device (docs/edge-cases.md, E1–E4).
ERR_UNABLE_TO_CONNECT = "901"
ERR_TIMEOUT = "902"
ERR_UNEXPECTED_PAYLOAD = "904"
ERR_UNREACHABLE = "905"
ERR_KEY_OR_VERSION = "914"


class ErrorKind(StrEnum):
    """What a failed exchange means for the user (config flow errors / reauth / backoff)."""

    CANNOT_CONNECT = "cannot_connect"
    DEVICE_BUSY = "device_busy"
    INVALID_AUTH = "invalid_auth"
    UNSUPPORTED_DEVICE = "unsupported_device"  # answered, but without the DPs of the chosen type (E30)
    UNKNOWN = "unknown"


class TcpProbe(StrEnum):
    """Outcome of a bare TCP connect to the device's port."""

    UNREACHABLE = "unreachable"  # connect failed (host down, timeout, no route)
    REFUSED = "refused"  # connection refused
    RESET = "reset"  # accepted, then reset (A1) or closed (P4) by the device: no free session (E1, E28)
    ACCEPTED = "accepted"  # accepted and held open: the device is free for a client


class ProtocolError(Exception):
    """A device response that carries no usable data points."""

    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


def tuya_error_code(response: Any) -> str | None:
    """TinyTuya returns errors as dicts like {"Err": "901", "Error": "..."}."""
    if isinstance(response, Mapping) and ("Err" in response or "Error" in response):
        return str(response.get("Err")) if response.get("Err") is not None else None
    return None


def parse_dps(response: Any, *, require_nonempty: bool = True) -> dict[str, Any]:
    """Return the DPS dict (string keys) from a status reply or a pushed frame.

    Pushed frames may be partial (E6) and heartbeat acks carry no DPs: pass
    require_nonempty=False for pushes and treat an empty result as "nothing to merge".
    """
    if response is None and not require_nonempty:
        return {}
    if not isinstance(response, Mapping):
        raise ProtocolError(f"unexpected response type: {type(response).__name__}")
    code = tuya_error_code(response)
    if code is not None or "Error" in response:
        raise ProtocolError(f"device error {code}: {response.get('Error', 'unknown')}", code)
    dps = response.get("dps")
    if dps is None:
        if require_nonempty:
            raise ProtocolError("response has no 'dps' field")
        return {}
    if not isinstance(dps, Mapping):
        raise ProtocolError(f"'dps' is {type(dps).__name__}, expected a mapping")
    if require_nonempty and not dps:
        raise ProtocolError("response contains an empty 'dps' mapping")
    return {str(k): v for k, v in dps.items()}


def merge_dps(current: Mapping[str, Any], update: Mapping[str, Any]) -> dict[str, Any]:
    """Apply a (possibly partial) push on top of the last known full state (E6)."""
    merged = dict(current)
    merged.update(update)
    return merged


def classify(code: str | None, probe: TcpProbe | None = None) -> ErrorKind:
    """Map a TinyTuya error code (+ an optional TCP probe) to what it means.

    - The port accepting then resetting/closing: every local session is taken (E1, E27). That wins
      over 904, because the P4 bulb answers a client beyond its 3 sessions with 904 (E28).
    - 904/914 on a reachable host with a free session: wrong Local Key or protocol version (E2, E3).
    - 902 while the port accepts and holds: the device is there but did not answer us, so key/version (E3).
    - everything else that fails to connect: cannot connect (E4, E15).
    """
    if probe is TcpProbe.RESET:
        return ErrorKind.DEVICE_BUSY
    if code in (ERR_UNEXPECTED_PAYLOAD, ERR_KEY_OR_VERSION):
        return ErrorKind.CANNOT_CONNECT if probe in (TcpProbe.UNREACHABLE, TcpProbe.REFUSED) else ErrorKind.INVALID_AUTH
    if code == ERR_TIMEOUT and probe is TcpProbe.ACCEPTED:
        return ErrorKind.INVALID_AUTH
    if code in (ERR_UNABLE_TO_CONNECT, ERR_UNREACHABLE, ERR_TIMEOUT):
        return ErrorKind.CANNOT_CONNECT
    return ErrorKind.UNKNOWN


def probe_tcp(host: str, port: int, timeout: float = 3.0) -> TcpProbe:
    """Blocking. Connect, then wait briefly: a busy device accepts and immediately resets (E1)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        try:
            sock.connect((host, port))
        except ConnectionRefusedError:
            return TcpProbe.REFUSED
        except (ConnectionResetError, ConnectionAbortedError):
            # The handshake completed and the device reset at once; the RST can win the race
            # against connect() returning (about 4% of attempts on macOS loopback).
            return TcpProbe.RESET
        except OSError:
            return TcpProbe.UNREACHABLE
        try:
            data = sock.recv(64)
        except TimeoutError:
            return TcpProbe.ACCEPTED
        except ConnectionResetError:
            return TcpProbe.RESET
        except OSError as exc:
            return TcpProbe.RESET if exc.errno in (errno.ECONNRESET, errno.EPIPE) else TcpProbe.UNREACHABLE
        return TcpProbe.RESET if data == b"" else TcpProbe.ACCEPTED
    finally:
        sock.close()


@dataclass(frozen=True, slots=True)
class DeviceState:
    """Scaled view of the device's DPs. None means "not reported yet"."""

    relay: bool | None = None
    power_w: float | None = None
    voltage_v: float | None = None
    current_ma: float | None = None
    over_current: bool | None = None

    @classmethod
    def from_dps(cls, dps: Mapping[str, Any]) -> DeviceState:
        return cls(
            relay=_as_bool(dps.get(DP_RELAY)),
            power_w=_scaled(dps.get(DP_POWER), SCALE_POWER),
            voltage_v=_scaled(dps.get(DP_VOLTAGE), SCALE_VOLTAGE),
            current_ma=_scaled(dps.get(DP_CURRENT), SCALE_CURRENT),
            over_current=_as_bool(dps.get(DP_OVER_CURRENT)),
        )


def gate_by_relay(state: DeviceState) -> DeviceState:
    """E25: while the relay reports OFF, power and current are 0.

    The device keeps reporting its last metered power for up to ~80 s after the relay opens
    (seen in status() replies too), but no current can flow to the load. Voltage is untouched.
    If the relay state is unknown (None), nothing is changed.
    """
    if state.relay is False:
        return replace(
            state,
            power_w=None if state.power_w is None else 0.0,
            current_ma=None if state.current_ma is None else 0.0,
        )
    return state


def _as_bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _scaled(value: Any, divisor: int) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value / divisor


class EnergyIntegrator:
    """Local kWh from power samples (DP3 is cloud-only, E11).

    Trapezoidal integration between consecutive samples. Intervals longer than max_gap_s
    (e.g. the device was unavailable) are not integrated: the next sample only re-baselines.
    The total never decreases.
    """

    def __init__(self, total_kwh: float = 0.0, max_gap_s: float = ENERGY_MAX_GAP_S) -> None:
        if total_kwh < 0:
            raise ValueError("total_kwh must be >= 0")
        self.total_kwh = total_kwh
        self.max_gap_s = max_gap_s
        self._last: tuple[float, float] | None = None

    def add(self, timestamp_s: float, power_w: float) -> float:
        """Feed a power sample (monotonic seconds, watts). Returns the running total in kWh."""
        power_w = max(power_w, 0.0)
        if self._last is not None:
            last_t, last_p = self._last
            dt = timestamp_s - last_t
            if dt <= 0:
                return self.total_kwh  # out-of-order or duplicate sample: ignore
            if dt <= self.max_gap_s:
                self.total_kwh += (last_p + power_w) / 2 * dt / 3_600_000
        self._last = (timestamp_s, power_w)
        return self.total_kwh

    def break_baseline(self) -> None:
        """Call when the device becomes unavailable: the gap is not integrated."""
        self._last = None


def redact(text: str, secrets: Iterable[str]) -> str:
    for secret in sorted({s for s in secrets if s}, key=len, reverse=True):
        text = text.replace(secret, "**REDACTED**")
    return text


# --- P4 bulb (B3): pure codecs and the turn_on command (E29, E31, E32) ------------------------
# Home Assistant scales: brightness 1-255, hue 0-360°, saturation 0-100 %, colour temperature in K.


def parse_hsv(raw: Any) -> tuple[int, int, int] | None:
    """DP 24 "hhhhssssvvvv" (hex) → (h 0-360, s 0-1000, v 0-1000); None if malformed."""
    if not isinstance(raw, str) or len(raw) != 12:
        return None
    try:
        h, s, v = (int(raw[i : i + 4], 16) for i in (0, 4, 8))
    except ValueError:
        return None
    if h > 360 or s > 1000 or v > 1000:
        return None
    return h, s, v


def format_hsv(h: float, s: float, v: float) -> str:
    """(h 0-360, s 0-1000, v 0-1000) → DP 24 string, lower-case like the bulb sends it."""
    h_i = int(round(h)) % 360  # 360° is 0°
    s_i = _clamp(int(round(s)), 0, BULB_LEVEL_MAX)
    v_i = _clamp(int(round(v)), 0, BULB_LEVEL_MAX)
    return f"{h_i:04x}{s_i:04x}{v_i:04x}"


def level_to_brightness(level: Any) -> int | None:
    """Bulb 10-1000 (DP 22, or v of DP 24) → HA 1-255."""
    if isinstance(level, bool) or not isinstance(level, int | float):
        return None
    level = _clamp(level, BULB_LEVEL_MIN, BULB_LEVEL_MAX)
    return _clamp(round(1 + (level - BULB_LEVEL_MIN) * 254 / (BULB_LEVEL_MAX - BULB_LEVEL_MIN)), 1, 255)


def brightness_to_level(brightness: float) -> int:
    """HA 1-255 → bulb 10-1000, never below 10 (E31)."""
    brightness = _clamp(brightness, 1, 255)
    return _clamp(round(BULB_LEVEL_MIN + (brightness - 1) * (BULB_LEVEL_MAX - BULB_LEVEL_MIN) / 254), BULB_LEVEL_MIN, BULB_LEVEL_MAX)


def temp_to_kelvin(raw: Any) -> int | None:
    """DP 23 0 (warm) - 1000 (cold) → 2700-6500 K, linear (E32)."""
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None
    raw = _clamp(raw, 0, 1000)
    return round(BULB_MIN_KELVIN + raw * (BULB_MAX_KELVIN - BULB_MIN_KELVIN) / 1000)


def kelvin_to_temp(kelvin: float) -> int:
    kelvin = _clamp(kelvin, BULB_MIN_KELVIN, BULB_MAX_KELVIN)
    return round((kelvin - BULB_MIN_KELVIN) * 1000 / (BULB_MAX_KELVIN - BULB_MIN_KELVIN))


@dataclass(frozen=True, slots=True)
class BulbState:
    """HA view of the bulb's DPs. None means "not reported yet" (or malformed)."""

    is_on: bool | None = None
    mode: str | None = None
    brightness: int | None = None  # of the current mode (E31)
    color_temp_kelvin: int | None = None
    hs_color: tuple[float, float] | None = None

    @classmethod
    def from_dps(cls, dps: Mapping[str, Any]) -> BulbState:
        mode = dps.get(DP_LIGHT_MODE)
        mode = mode if isinstance(mode, str) else None
        hsv = parse_hsv(dps.get(DP_COLOUR))
        if mode == MODE_WHITE:
            brightness = level_to_brightness(dps.get(DP_BRIGHTNESS))
        else:  # colour, and scene/music (E29): the colour value is the closest thing we have
            brightness = level_to_brightness(hsv[2]) if hsv is not None else None
        return cls(
            is_on=_as_bool(dps.get(DP_LIGHT_ON)),
            mode=mode,
            brightness=brightness,
            color_temp_kelvin=temp_to_kelvin(dps.get(DP_COLOR_TEMP)),
            hs_color=(float(hsv[0]), hsv[1] / 10) if hsv is not None else None,
        )


def bulb_turn_on_command(
    dps: Mapping[str, Any],
    *,
    brightness: float | None = None,
    color_temp_kelvin: float | None = None,
    hs_color: tuple[float, float] | None = None,
) -> dict[str, Any]:
    """The ONE write for a light.turn_on, from the bulb's current DPs. {} = nothing to change.

    - Turning on is in the same message as any setting.
    - A colour temperature switches to white (DP 21/23, plus DP 22 for a brightness); a colour
      switches to colour (DP 21/24, v = the requested or the current brightness).
    - Brightness alone goes to the DP of the current mode (E31); in scene/music mode it switches
      to white, like the Tuya app (E29).
    Only DPs whose value changes are sent: the bulb pushes back only what changed, so an
    unchanged value would never be confirmed (E35).
    """
    command: dict[str, Any] = {}
    if dps.get(DP_LIGHT_ON) is not True:
        command[DP_LIGHT_ON] = True
    mode = dps.get(DP_LIGHT_MODE)
    current_hsv = parse_hsv(dps.get(DP_COLOUR))

    def set_mode(new_mode: str) -> None:
        if mode != new_mode:
            command[DP_LIGHT_MODE] = new_mode

    if color_temp_kelvin is not None:
        set_mode(MODE_WHITE)
        command[DP_COLOR_TEMP] = kelvin_to_temp(color_temp_kelvin)
        if brightness is not None:
            command[DP_BRIGHTNESS] = brightness_to_level(brightness)
    elif hs_color is not None:
        set_mode(MODE_COLOUR)
        if brightness is not None:
            value = brightness_to_level(brightness)
        elif current_hsv is not None and current_hsv[2] >= BULB_LEVEL_MIN:
            value = current_hsv[2]
        else:
            value = BULB_LEVEL_MAX
        command[DP_COLOUR] = format_hsv(hs_color[0], hs_color[1] * 10, value)
    elif brightness is not None:
        level = brightness_to_level(brightness)
        if mode == MODE_COLOUR and current_hsv is not None:
            command[DP_COLOUR] = format_hsv(current_hsv[0], current_hsv[1], level)
        else:
            set_mode(MODE_WHITE)
            command[DP_BRIGHTNESS] = level
    return {dp: value for dp, value in command.items() if dps.get(dp) != value}


def _clamp(value: Any, low: Any, high: Any) -> Any:
    return max(low, min(high, value))
