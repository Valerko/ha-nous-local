"""Base entity: device info, unique IDs and availability from the push coordinator."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_DEVICE_ID, DOMAIN
from .coordinator import NousCoordinator


class NousEntity(CoordinatorEntity[NousCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: NousCoordinator, key: str) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        assert entry is not None
        device_id = entry.data[CONF_DEVICE_ID]
        self._attr_unique_id = f"{device_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            manufacturer="NOUS",
            model=coordinator.profile.model,
            name=coordinator.profile.name,
        )

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data is not None
