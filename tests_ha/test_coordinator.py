"""NousCoordinator and entry setup/unload, with the worker thread driven by a scripted client."""

from __future__ import annotations

import threading
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nous import platforms_for
from custom_components.nous.const import (
    CONF_DEVICE_ID,
    CONF_DEVICE_TYPE,
    CONF_LOCAL_KEY,
    CONF_PROTOCOL_VERSION,
    DOMAIN,
)
from custom_components.nous.coordinator import NousCoordinator
from custom_components.nous.devices import BULB_P4
from custom_components.nous.protocol import DeviceState, ErrorKind, TcpProbe

from .fakes import FULL, FakeClient

ENTRY_DATA = {
    CONF_HOST: "192.0.2.1",  # TEST-NET: never reached, the client is faked
    CONF_DEVICE_ID: "fake-device-id",
    CONF_LOCAL_KEY: "fake-local-key",
    CONF_PROTOCOL_VERSION: "3.3",
}


class StubConnection:
    """Captures the coordinator's thread-safe callbacks; tests fire them from another thread."""

    def __init__(self, on_dps, on_unavailable, on_auth_failed) -> None:
        self.on_dps, self.on_unavailable, self.on_auth_failed = on_dps, on_unavailable, on_auth_failed
        self.started = self.stopped = False

    def start(self) -> None:
        self.started = True

    def stop(self, timeout: float | None = None) -> None:
        self.stopped = True

    def fire(self, func, *args: Any) -> None:
        thread = threading.Thread(target=func, args=args)
        thread.start()
        thread.join()


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, unique_id="fake-device-id")
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
async def coord(hass: HomeAssistant, entry, clock):
    coordinator = NousCoordinator(hass, entry, StubConnection, clock=clock)
    coordinator.start()
    yield coordinator
    await coordinator.async_shutdown()


async def test_full_status_then_partial_push(hass: HomeAssistant, coord) -> None:
    conn: StubConnection = coord.connection
    assert conn.started
    conn.fire(conn.on_dps, FULL["dps"], True)
    await hass.async_block_till_done()
    assert coord.last_update_success
    assert coord.data.state.relay is True
    assert coord.data.state.power_w == 19.0
    assert coord.data.state.voltage_v == 242.2

    conn.fire(conn.on_dps, {"5": 0, "4": 0}, False)  # E6: only the changed DPs
    await hass.async_block_till_done()
    assert coord.data.state.power_w == 0.0
    assert coord.data.state.voltage_v == 242.2  # kept from the full status
    assert coord.data.state.relay is True


async def test_unavailable_and_recovery_take_relay_from_device(hass: HomeAssistant, coord) -> None:
    """E4 + E5: unavailable while offline; after power-up the new full status replaces the old state."""
    conn: StubConnection = coord.connection
    conn.fire(conn.on_dps, FULL["dps"], True)
    await hass.async_block_till_done()
    conn.fire(conn.on_unavailable, ErrorKind.CANNOT_CONNECT, "905")
    await hass.async_block_till_done()
    assert not coord.last_update_success
    assert coord.last_error is ErrorKind.CANNOT_CONNECT
    assert coord.unavailable_since is not None

    conn.fire(conn.on_dps, {"1": False, "4": 0, "5": 0, "6": 2400, "7": False}, True)
    await hass.async_block_till_done()
    assert coord.last_update_success
    assert coord.data.state.relay is False
    assert "2" not in coord.data.dps  # a full status replaces, it does not merge
    assert coord.last_error is None and coord.unavailable_since is None


async def test_energy_integrates_pushes_and_skips_unavailable_gap(hass: HomeAssistant, coord, clock) -> None:
    """E11: 1000 W for one hour of 60 s samples = 1 kWh; the offline gap adds nothing."""
    conn: StubConnection = coord.connection

    async def fire(func, *args):
        conn.fire(func, *args)
        await hass.async_block_till_done()  # callbacks read the clock when they run on the loop

    await fire(conn.on_dps, {**FULL["dps"], "5": 10000}, True)
    for _ in range(60):
        clock.t += 60
        await fire(conn.on_dps, {"5": 10000}, False)
    assert coord.data.energy_kwh == pytest.approx(1.0)

    await fire(conn.on_unavailable, ErrorKind.CANNOT_CONNECT, "offline")
    clock.t += 60  # within the max gap, but the baseline was broken by unavailability
    await fire(conn.on_dps, {**FULL["dps"], "5": 10000}, True)
    assert coord.energy_kwh == pytest.approx(1.0)

    conn.fire(conn.on_dps, {"6": 2401}, False)  # no power in the push: no sample
    await hass.async_block_till_done()
    assert coord.energy_kwh == pytest.approx(1.0)


async def test_stale_power_after_relay_off_is_zero_and_not_integrated(hass: HomeAssistant, coord, clock) -> None:
    """E25 (live 2026-12-02): after OFF the device kept reporting 4.5 W for ~78 s, even in status()."""
    conn: StubConnection = coord.connection

    async def fire(func, *args):
        conn.fire(func, *args)
        await hass.async_block_till_done()

    await fire(conn.on_dps, {**FULL["dps"], "5": 10000}, True)  # on, 1000 W
    clock.t += 36
    await fire(conn.on_dps, {"1": False}, False)  # relay OFF, no metering in the push
    assert coord.data.state.power_w == 0.0
    assert coord.data.state.current_ma == 0.0
    assert coord.data.state.voltage_v == 242.2
    assert coord.data.dps["5"] == 10000  # raw value kept for diagnostics
    after_off = coord.energy_kwh
    assert after_off == pytest.approx(0.005)  # trapezoid 1000 W → 0 W over 36 s

    for _ in range(16):  # ~80 s of stale 1000 W pushes and status replies
        clock.t += 5
        await fire(conn.on_dps, {"5": 10000, "4": 4100}, False)
    clock.t += 5
    await fire(conn.on_dps, {**FULL["dps"], "1": False, "5": 10000}, True)
    assert coord.energy_kwh == pytest.approx(after_off)
    assert coord.data.state.power_w == 0.0

    clock.t += 5
    await fire(conn.on_dps, {"1": True}, False)  # back on: reported values count again
    assert coord.data.state.power_w == 1000.0


async def test_restore_energy_adds_once(hass: HomeAssistant, coord, clock) -> None:
    """E11: the restored total is added to what was integrated since connecting, only once."""
    conn: StubConnection = coord.connection
    conn.fire(conn.on_dps, {**FULL["dps"], "5": 36000}, True)  # 3600 W
    await hass.async_block_till_done()
    clock.t += 60
    conn.fire(conn.on_dps, {"5": 36000}, False)  # +0.06 kWh
    await hass.async_block_till_done()
    coord.async_restore_energy(12.5)
    assert coord.energy_kwh == pytest.approx(12.56)
    coord.async_restore_energy(3.0)
    coord.async_restore_energy(99.0)
    assert coord.energy_kwh == pytest.approx(12.56)


async def test_restore_ignores_negative(hass: HomeAssistant, coord) -> None:
    coord.async_restore_energy(-1.0)
    coord.async_restore_energy(2.0)
    assert coord.energy_kwh == 2.0


async def test_auth_failure_starts_reauth(hass: HomeAssistant, coord, entry) -> None:
    conn: StubConnection = coord.connection
    with patch.object(entry, "async_start_reauth") as start_reauth:
        conn.fire(conn.on_auth_failed)
        await hass.async_block_till_done()
    assert coord.auth_failed
    start_reauth.assert_called_once_with(hass)


async def test_first_result_reports_error_kind(hass: HomeAssistant, coord) -> None:
    conn: StubConnection = coord.connection
    conn.fire(conn.on_unavailable, ErrorKind.DEVICE_BUSY, "reset")
    assert await coord.async_wait_first_result(1) is ErrorKind.DEVICE_BUSY


async def test_first_result_times_out_as_cannot_connect(hass: HomeAssistant, coord) -> None:
    assert await coord.async_wait_first_result(0.01) is ErrorKind.CANNOT_CONNECT


async def test_shutdown_stops_connection(hass: HomeAssistant, entry, clock) -> None:
    coordinator = NousCoordinator(hass, entry, StubConnection, clock=clock)
    await coordinator.async_shutdown()
    assert coordinator.connection.stopped


async def test_busy_repair_issue_after_ten_minutes(hass: HomeAssistant, coord, entry, clock) -> None:
    """E1: a repair issue only after 10 min of busy; it disappears when the socket answers again."""
    conn: StubConnection = coord.connection
    issue_id = f"device_busy_{entry.entry_id}"
    registry = ir.async_get(hass)

    async def busy_after(seconds: float) -> None:
        clock.t += seconds
        conn.fire(conn.on_unavailable, ErrorKind.DEVICE_BUSY, "reset")
        await hass.async_block_till_done()

    await busy_after(0)
    await busy_after(540)
    assert registry.async_get_issue(DOMAIN, issue_id) is None
    await busy_after(60)
    issue = registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_placeholders == {"host": "192.0.2.1"}

    conn.fire(conn.on_dps, FULL["dps"], True)
    await hass.async_block_till_done()
    assert registry.async_get_issue(DOMAIN, issue_id) is None
    assert coord.busy_since is None


async def test_busy_clock_restarts_after_other_errors(hass: HomeAssistant, coord, entry, clock) -> None:
    conn: StubConnection = coord.connection
    conn.fire(conn.on_unavailable, ErrorKind.DEVICE_BUSY, "reset")
    await hass.async_block_till_done()
    clock.t += 300
    conn.fire(conn.on_unavailable, ErrorKind.CANNOT_CONNECT, "unplugged")
    await hass.async_block_till_done()
    assert coord.busy_since is None
    clock.t += 400
    conn.fire(conn.on_unavailable, ErrorKind.DEVICE_BUSY, "reset")
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"device_busy_{entry.entry_id}") is None


# -- entry setup / unload with the real connection thread and a scripted client ---------------


def _patch_client(client: FakeClient, probe: TcpProbe = TcpProbe.ACCEPTED):
    return (
        patch("custom_components.nous.make_tinytuya_client", lambda *args: client),
        patch("custom_components.nous.connection.probe_tcp", lambda *args: probe),
    )


async def test_setup_and_unload_entry(hass: HomeAssistant, entry) -> None:
    client = FakeClient()
    p1, p2 = _patch_client(client)
    with p1, p2:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        coordinator: NousCoordinator = entry.runtime_data
        assert coordinator.data.state.relay is True
        assert coordinator.connection.is_alive

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert not coordinator.connection.is_alive
    assert client.closed
    assert client.writes == []


@pytest.mark.parametrize(
    ("status", "probe", "expected_state"),
    [
        ({"Err": "904", "Error": "Unexpected Payload"}, TcpProbe.ACCEPTED, ConfigEntryState.SETUP_ERROR),  # E2 → reauth
        ({"Err": "901", "Error": "Unable to Connect"}, TcpProbe.RESET, ConfigEntryState.SETUP_RETRY),  # E1 busy
        ({"Err": "905", "Error": "Unreachable"}, TcpProbe.UNREACHABLE, ConfigEntryState.SETUP_RETRY),  # E4
    ],
)
async def test_setup_failures(hass: HomeAssistant, entry, status, probe, expected_state) -> None:
    client = FakeClient(statuses=[status])
    p1, p2 = _patch_client(client, probe)
    with p1, p2:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is expected_state
    assert client.closed
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    reauth = [f for f in flows if f["context"]["source"] == "reauth"]
    assert bool(reauth) == (expected_state is ConfigEntryState.SETUP_ERROR)  # E2: wrong key → reauth


# -- device types (B1) -------------------------------------------------------------------------

BULB_FULL = {"20": True, "21": "white", "22": 550, "23": 0, "24": "016403e803e8", "25": "000e0d0000000000000000c80000", "26": 0}


async def test_bulb_coordinator_keeps_raw_dps_without_metering(hass: HomeAssistant, clock) -> None:
    """A bulb entry: DPs are merged as for the socket; no scaled socket state, no energy."""
    entry = MockConfigEntry(domain=DOMAIN, data={**ENTRY_DATA, CONF_DEVICE_TYPE: "bulb_p4"}, unique_id="bulb-id")
    entry.add_to_hass(hass)
    coordinator = NousCoordinator(hass, entry, StubConnection, clock=clock)
    coordinator.start()
    try:
        assert coordinator.profile is BULB_P4
        conn: StubConnection = coordinator.connection
        conn.fire(conn.on_dps, BULB_FULL, True)
        await hass.async_block_till_done()
        clock.t += 60
        conn.fire(conn.on_dps, {"22": 1000}, False)
        await hass.async_block_till_done()
        assert coordinator.data.dps == {**BULB_FULL, "22": 1000}
        assert coordinator.data.state == DeviceState()
        assert coordinator.energy_kwh == 0.0
    finally:
        await coordinator.async_shutdown()


def test_platforms_follow_the_device_type() -> None:
    socket_entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA)  # no type: made for the socket
    bulb_entry = MockConfigEntry(domain=DOMAIN, data={**ENTRY_DATA, CONF_DEVICE_TYPE: "bulb_p4"})
    assert platforms_for(socket_entry) == [Platform.BINARY_SENSOR, Platform.SENSOR, Platform.SWITCH]
    assert platforms_for(bulb_entry) == [Platform.LIGHT]
