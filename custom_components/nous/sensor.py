"""Power, voltage, current and locally integrated energy.

E8: values are shown as reported while the relay is on (metering can trail relay changes).
E25: while the relay is off, power and current are 0 (the device reports stale power for up to ~80 s).
E9/E10: current is mostly ⌊P/V⌋ from the firmware, with unexplained outliers at low loads; shown as reported.
E11: energy is integrated locally from power, because DP3 is only sent to the cloud.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import NousConfigEntry
from .coordinator import NousCoordinator, NousData
from .entity import NousEntity


@dataclass(frozen=True, kw_only=True)
class NousSensorDescription(SensorEntityDescription):
    value: Callable[[NousData], float | None]


SENSORS: tuple[NousSensorDescription, ...] = (
    NousSensorDescription(
        key="power",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_display_precision=1,
        value=lambda data: data.state.power_w,
    ),
    NousSensorDescription(
        key="voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        suggested_display_precision=1,
        value=lambda data: data.state.voltage_v,
    ),
    NousSensorDescription(
        key="current",
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
        suggested_display_precision=0,
        value=lambda data: data.state.current_ma,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: NousConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = [NousSensor(coordinator, description) for description in SENSORS]
    entities.append(NousEnergySensor(coordinator))
    async_add_entities(entities)


class NousSensor(NousEntity, SensorEntity):
    entity_description: NousSensorDescription

    def __init__(self, coordinator: NousCoordinator, description: NousSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> float | None:
        data = self.coordinator.data
        return None if data is None else self.entity_description.value(data)


class NousEnergySensor(NousEntity, RestoreSensor):
    """kWh = ∫ power dt (trapezoidal, offline gaps skipped). Survives restarts via RestoreSensor."""

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_suggested_display_precision = 3
    _attr_translation_key = "energy_local"

    def __init__(self, coordinator: NousCoordinator) -> None:
        super().__init__(coordinator, "energy")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_sensor_data()
        if last is not None and isinstance(last.native_value, (int, float)):
            self.coordinator.async_restore_energy(float(last.native_value))
            self.async_write_ha_state()

    @property
    def native_value(self) -> float:
        return round(self.coordinator.energy_kwh, 6)
