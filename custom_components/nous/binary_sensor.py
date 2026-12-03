"""Over-current alarm (DP7), shown exactly as reported (E20: never seen triggered)."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import NousConfigEntry
from .coordinator import NousCoordinator
from .entity import NousEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: NousConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([NousOverCurrent(entry.runtime_data)])


class NousOverCurrent(NousEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "over_current"

    def __init__(self, coordinator: NousCoordinator) -> None:
        super().__init__(coordinator, "over_current")

    @property
    def is_on(self) -> bool | None:
        data = self.coordinator.data
        return None if data is None else data.state.over_current
