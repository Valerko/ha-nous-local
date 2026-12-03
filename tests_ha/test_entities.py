"""Sensors, the over-current binary sensor and diagnostics, set up through the real entry and thread."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import patch

import pytest
from homeassistant.components.sensor import SensorExtraStoredData
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry, mock_restore_cache_with_extra_data

from custom_components.nous.const import CONF_DEVICE_ID, CONF_LOCAL_KEY, DOMAIN
from custom_components.nous.diagnostics import async_get_config_entry_diagnostics
from custom_components.nous.protocol import ErrorKind, TcpProbe

from .fakes import FakeClient
from .test_coordinator import ENTRY_DATA

DEVICE_ID = ENTRY_DATA[CONF_DEVICE_ID]


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, unique_id=DEVICE_ID, title="NOUS A1 (192.0.2.1)")
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
async def loaded(hass: HomeAssistant, entry):
    """Set up with a scripted client; yields it. Unloads (stops the thread) afterwards."""
    client = FakeClient()
    with (
        patch("custom_components.nous.make_tinytuya_client", lambda *args: client),
        patch("custom_components.nous.connection.probe_tcp", lambda *args: TcpProbe.ACCEPTED),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        yield client
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


def entity_id(hass: HomeAssistant, platform: str, key: str) -> str:
    eid = er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{DEVICE_ID}_{key}")
    assert eid is not None, key
    return eid


async def wait_state(hass: HomeAssistant, eid: str, expected: str, timeout: float = 2.0) -> State:
    """Pushes come from the worker thread: poll the state machine for a bounded time."""
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        await hass.async_block_till_done()
        state = hass.states.get(eid)
        if (state is not None and state.state == expected) or asyncio.get_running_loop().time() > deadline:
            return state
        await asyncio.sleep(0.01)


async def test_entities_from_full_status(hass: HomeAssistant, loaded) -> None:
    """E13: scales hard-coded (DP5/DP6 ÷10, DP4 mA). FULL = 190 → 19.0 W, 2422 → 242.2 V, 80 mA."""
    power = hass.states.get(entity_id(hass, "sensor", "power"))
    assert power.state == "19.0"
    assert power.attributes["unit_of_measurement"] == "W"
    assert power.attributes["device_class"] == "power"
    assert power.attributes["state_class"] == "measurement"

    voltage = hass.states.get(entity_id(hass, "sensor", "voltage"))
    assert (voltage.state, voltage.attributes["unit_of_measurement"]) == ("242.2", "V")

    current = hass.states.get(entity_id(hass, "sensor", "current"))
    assert (current.state, current.attributes["unit_of_measurement"]) == ("80.0", "mA")  # shown as 80 (display precision 0)

    energy = hass.states.get(entity_id(hass, "sensor", "energy"))
    assert energy.state == "0.0"
    assert energy.attributes["unit_of_measurement"] == "kWh"
    assert energy.attributes["device_class"] == "energy"
    assert energy.attributes["state_class"] == "total_increasing"
    assert energy.entity_id == "sensor.nous_a1_energy_local"

    alarm_id = entity_id(hass, "binary_sensor", "over_current")
    assert hass.states.get(alarm_id).state == STATE_OFF
    assert er.async_get(hass).async_get(alarm_id).entity_category == "diagnostic"
    assert loaded.writes == []


async def test_push_updates_only_changed_values(hass: HomeAssistant, loaded) -> None:
    """E6 + E8: a partial push changes power/current; voltage stays; power is shown as reported."""
    loaded.pushes.append({"dps": {"4": 0, "5": 0}})
    power_id = entity_id(hass, "sensor", "power")
    assert (await wait_state(hass, power_id, "0.0")).state == "0.0"
    assert hass.states.get(entity_id(hass, "sensor", "current")).state == "0.0"
    assert hass.states.get(entity_id(hass, "sensor", "voltage")).state == "242.2"


async def test_over_current_alarm_reported_as_is(hass: HomeAssistant, loaded) -> None:
    """E20: DP7 true → problem on; the relay state is not inferred from it."""
    loaded.pushes.append({"dps": {"7": True}})
    alarm_id = entity_id(hass, "binary_sensor", "over_current")
    assert (await wait_state(hass, alarm_id, STATE_ON)).state == STATE_ON


async def test_entities_unavailable_then_recover(hass: HomeAssistant, entry, loaded) -> None:
    """E4: all entities go unavailable when the session drops and return with the next status."""
    coordinator = entry.runtime_data
    coordinator._handle_unavailable(ErrorKind.CANNOT_CONNECT, "905")  # as the thread would, on the loop
    await hass.async_block_till_done()
    for platform, key in (("sensor", "power"), ("sensor", "energy"), ("binary_sensor", "over_current")):
        assert hass.states.get(entity_id(hass, platform, key)).state == STATE_UNAVAILABLE

    coordinator._handle_dps({"1": False, "4": 0, "5": 0, "6": 2400, "7": False}, True)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id(hass, "sensor", "power")).state == "0.0"
    assert hass.states.get(entity_id(hass, "sensor", "voltage")).state == "240.0"


async def test_energy_restored_after_restart(hass: HomeAssistant, entry) -> None:
    """E11: the energy total survives a restart (RestoreSensor)."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("sensor.nous_a1_energy_local", "12.5"),
                SensorExtraStoredData(native_value=12.5, native_unit_of_measurement="kWh").as_dict(),
            )
        ],
    )
    client = FakeClient()
    with (
        patch("custom_components.nous.make_tinytuya_client", lambda *args: client),
        patch("custom_components.nous.connection.probe_tcp", lambda *args: TcpProbe.ACCEPTED),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert hass.states.get("sensor.nous_a1_energy_local").state == "12.5"
        assert entry.runtime_data.energy_kwh == 12.5
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_diagnostics_redact_secrets(hass: HomeAssistant, entry, loaded) -> None:
    diag = await async_get_config_entry_diagnostics(hass, entry)
    dumped = json.dumps(diag, default=str)
    assert ENTRY_DATA[CONF_LOCAL_KEY] not in dumped
    assert DEVICE_ID not in dumped
    assert diag["entry"][CONF_LOCAL_KEY] == "**REDACTED**"
    assert diag["entry"][CONF_DEVICE_ID] == "**REDACTED**"
    assert diag["raw_dps"]["5"] == 190  # unscaled, as reported (E10)
    assert diag["available"] is True
    assert diag["connection"]["alive"] is True


# -- switch (M5) -------------------------------------------------------------------------------


async def test_switch_follows_device_confirmation(hass: HomeAssistant, loaded) -> None:
    switch_id = entity_id(hass, "switch", "relay")
    assert switch_id == "switch.nous_a1"
    assert hass.states.get(switch_id).state == STATE_ON  # from the device's status (E5)

    await hass.services.async_call("switch", "turn_off", {"entity_id": switch_id}, blocking=True)
    assert loaded.writes == [("set_value", (1, False), {"nowait": True})]
    assert (await wait_state(hass, switch_id, STATE_OFF)).state == STATE_OFF


async def test_switch_is_not_optimistic(hass: HomeAssistant, loaded) -> None:
    """E18: without the device's confirmation the state does not change."""
    loaded.confirm_writes = False
    switch_id = entity_id(hass, "switch", "relay")
    await hass.services.async_call("switch", "turn_off", {"entity_id": switch_id}, blocking=True)
    await asyncio.sleep(0.2)
    await hass.async_block_till_done()
    assert hass.states.get(switch_id).state == STATE_ON


async def test_command_while_disconnected_raises(hass: HomeAssistant, entry, loaded) -> None:
    """E17: a clear error, and nothing is sent later."""
    coordinator = entry.runtime_data
    coordinator.connection.connected = False
    with pytest.raises(HomeAssistantError) as err:
        await coordinator.async_set_dps({"1": True})
    assert err.value.translation_key == "not_connected"
    assert loaded.writes == []


async def test_power_and_current_zero_while_relay_off(hass: HomeAssistant, loaded) -> None:
    """E25: a stale power push after OFF is shown as 0; voltage stays as reported."""
    loaded.pushes.extend([{"dps": {"1": False}}, {"dps": {"4": 18, "5": 45, "6": 2438}}])
    voltage_id = entity_id(hass, "sensor", "voltage")
    assert (await wait_state(hass, voltage_id, "243.8")).state == "243.8"
    assert hass.states.get(entity_id(hass, "sensor", "power")).state == "0.0"
    assert hass.states.get(entity_id(hass, "sensor", "current")).state == "0.0"
