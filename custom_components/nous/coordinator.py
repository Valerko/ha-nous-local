"""Push coordinator: owns the connection thread, holds the merged state and availability, and
(for the A1 socket) the scaled metering and energy.

Edge-case IDs (E1, E5, ...) refer to docs/ha-integration-plan.md §8.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .connection import CommandError, NotConnectedError, NousConnection
from .const import BUSY_ISSUE_AFTER_S, CONF_DEVICE_TYPE, DOMAIN, DP_POWER, DP_RELAY
from .devices import DeviceProfile, DeviceType, profile_for_type
from .protocol import DeviceState, EnergyIntegrator, ErrorKind, gate_by_relay, merge_dps

_LOGGER = logging.getLogger(__name__)

COMMAND_WAIT_S = 10.0  # backstop; the thread fails unsent commands after COMMAND_TIMEOUT_S

# Callbacks the connection calls from its worker thread.
ConnectionFactory = Callable[
    [
        Callable[[dict[str, Any], bool], None],  # on_dps
        Callable[[ErrorKind, str], None],  # on_unavailable
        Callable[[], None],  # on_auth_failed
    ],
    NousConnection,
]


@dataclass(frozen=True, slots=True)
class NousData:
    """What entities read. dps are raw (merged); state is the socket's scaled view (empty for other types)."""

    dps: dict[str, Any] = field(default_factory=dict)
    state: DeviceState = field(default_factory=DeviceState)
    energy_kwh: float = 0.0


class NousCoordinator(DataUpdateCoordinator[NousData]):
    """No polling: the worker thread pushes updates in (iot_class local_push)."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        connection_factory: ConnectionFactory,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name=DOMAIN, update_interval=None)
        self._clock = clock
        self.profile: DeviceProfile = profile_for_type(entry.data.get(CONF_DEVICE_TYPE))
        self._is_socket = self.profile.type is DeviceType.SOCKET_A1
        self._dps: dict[str, Any] = {}
        self._energy = EnergyIntegrator()
        self._energy_restored = False
        self._first_result: asyncio.Future[ErrorKind | None] = hass.loop.create_future()
        self.last_error: ErrorKind | None = None
        self.last_error_message: str | None = None
        self.unavailable_since: float | None = None
        self.busy_since: float | None = None
        self.auth_failed = False
        self._connection = connection_factory(
            self._threadsafe(self._handle_dps),
            self._threadsafe(self._handle_unavailable),
            self._threadsafe(self._handle_auth_failed),
        )

    # -- lifecycle -------------------------------------------------------------------------

    def start(self) -> None:
        self._connection.start()

    async def async_wait_first_result(self, timeout: float) -> ErrorKind | None:
        """None once the first full status arrived, else the first error's kind.

        A timeout counts as cannot_connect (e.g. the device does not answer at all).
        """
        try:
            return await asyncio.wait_for(asyncio.shield(self._first_result), timeout)
        except TimeoutError:
            return ErrorKind.CANNOT_CONNECT

    async def async_shutdown(self) -> None:
        await super().async_shutdown()
        self._clear_busy_issue()
        await self.hass.async_add_executor_job(self._connection.stop)

    @property
    def connection(self) -> NousConnection:
        return self._connection

    # -- writes (M5, B1) -------------------------------------------------------------------

    async def async_set_dps(self, dps: Mapping[str, Any]) -> None:
        """Send a write of one or more DPs through the worker thread, as one message. The state
        changes only when the device confirms it with pushes, never optimistically (E18). Raises
        HomeAssistantError if there is no live session or the device rejects it (E17)."""
        try:
            await asyncio.wait_for(asyncio.wrap_future(self._connection.set_dps(dps)), COMMAND_WAIT_S)
        except NotConnectedError as exc:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="not_connected", translation_placeholders={"reason": str(exc)}
            ) from exc
        except (CommandError, TimeoutError) as exc:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="command_failed", translation_placeholders={"reason": str(exc) or "timeout"}
            ) from exc

    # -- energy (E11) ----------------------------------------------------------------------

    @property
    def energy_kwh(self) -> float:
        return self._energy.total_kwh

    @callback
    def async_restore_energy(self, total_kwh: float) -> None:
        """Add the total the energy sensor had before the restart, once.

        Adding (rather than replacing) keeps whatever was integrated between connecting and the
        sensor being restored. Later calls (e.g. the sensor re-added) are ignored, so the total
        never jumps or goes backwards.
        """
        if self._energy_restored or total_kwh < 0:
            return
        self._energy_restored = True
        self._energy.total_kwh += total_kwh

    # -- callbacks from the worker thread, run on the event loop ----------------------------

    def _threadsafe(self, func: Callable[..., None]) -> Callable[..., None]:
        def schedule(*args: Any) -> None:
            self.hass.loop.call_soon_threadsafe(func, *args)

        return schedule

    @callback
    def _handle_dps(self, dps: dict[str, Any], full: bool) -> None:
        # E5: a full status replaces everything (the relay state is never assumed or restored).
        # E6: a push only carries the DPs that changed.
        self._dps = dict(dps) if full else merge_dps(self._dps, dps)
        state = DeviceState()
        if self._is_socket:
            # E25: stale metering after the relay opens is shown as 0 and not integrated.
            state = gate_by_relay(DeviceState.from_dps(self._dps))
            if (DP_POWER in dps or DP_RELAY in dps) and state.power_w is not None:
                self._energy.add(self._clock(), state.power_w)
        self.last_error = None
        self.last_error_message = None
        self.unavailable_since = None
        self._clear_busy_issue()
        if not self._first_result.done():
            self._first_result.set_result(None)
        if self._is_socket:
            _LOGGER.debug(
                "%s: relay=%s power=%s W voltage=%s V current=%s mA alarm=%s energy=%.6f kWh",
                "status" if full else "push %s" % sorted(dps),
                state.relay, state.power_w, state.voltage_v, state.current_ma, state.over_current, self._energy.total_kwh,
            )
        else:
            _LOGGER.debug("%s: %s", "status" if full else "push", dps)
        self.async_set_updated_data(NousData(dict(self._dps), state, self._energy.total_kwh))

    @callback
    def _handle_unavailable(self, kind: ErrorKind, message: str) -> None:
        self.last_error = kind
        self.last_error_message = message
        if self.unavailable_since is None:
            self.unavailable_since = self._clock()
        self._energy.break_baseline()  # E11: the gap is not integrated
        self._track_busy(kind)
        if not self._first_result.done():
            self._first_result.set_result(kind)
        self.async_set_update_error(UpdateFailed(f"{kind}: {message}"))

    @callback
    def _handle_auth_failed(self) -> None:
        # E2: the Local Key rotated (re-pair). The thread has stopped; ask the user for the new key.
        self.auth_failed = True
        if self.config_entry is not None:
            self.config_entry.async_start_reauth(self.hass)

    # -- repair issue when other clients hold every local session (E1, E27) ----------------

    @property
    def _busy_issue_id(self) -> str:
        entry_id = self.config_entry.entry_id if self.config_entry is not None else "unknown"
        return f"device_busy_{entry_id}"

    @callback
    def _track_busy(self, kind: ErrorKind) -> None:
        if kind is not ErrorKind.DEVICE_BUSY:
            self._clear_busy_issue()
            return
        now = self._clock()
        if self.busy_since is None:
            self.busy_since = now
        if now - self.busy_since >= BUSY_ISSUE_AFTER_S:
            host = self.config_entry.data.get(CONF_HOST, "") if self.config_entry is not None else ""
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                self._busy_issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="device_busy",
                translation_placeholders={"host": host},
            )

    @callback
    def _clear_busy_issue(self) -> None:
        if self.busy_since is not None:
            self.busy_since = None
            ir.async_delete_issue(self.hass, DOMAIN, self._busy_issue_id)
