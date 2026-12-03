"""Relay switch (DP1). Not optimistic: the state follows the device's confirmation (E18).

E5: after power-up the state is whatever the device reports; HA never restores it.
E17: commands fail with a clear error while disconnected; they are never queued for later.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import NousConfigEntry
from .const import DP_RELAY
from .coordinator import NousCoordinator
from .entity import NousEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: NousConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([NousSwitch(entry.runtime_data)])


class NousSwitch(NousEntity, SwitchEntity):
    _attr_device_class = SwitchDeviceClass.OUTLET
    _attr_name = None  # the device's main feature: entity is named after the device

    def __init__(self, coordinator: NousCoordinator) -> None:
        super().__init__(coordinator, "relay")

    @property
    def is_on(self) -> bool | None:
        data = self.coordinator.data
        return None if data is None else data.state.relay

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_dps({DP_RELAY: True})

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_dps({DP_RELAY: False})
