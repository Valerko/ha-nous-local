"""P4 bulb light: on/off, brightness, colour temperature (2700-6500 K) and HS colour.

Not optimistic: the state follows the bulb's confirmation pushes (E18). Every turn_on is ONE write,
built from the current DPs by protocol.bulb_turn_on_command (E29, E31, E32). Scenes, music,
countdown and power-on behaviour are not exposed in v1.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_HS_COLOR,
    ColorMode,
    LightEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import NousConfigEntry
from .const import BULB_MAX_KELVIN, BULB_MIN_KELVIN, DP_LIGHT_ON, MODE_WHITE
from .coordinator import NousCoordinator
from .entity import NousEntity
from .protocol import BulbState, bulb_turn_on_command

ATTR_BULB_MODE = "bulb_mode"


async def async_setup_entry(
    hass: HomeAssistant, entry: NousConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([NousLight(entry.runtime_data)])


class NousLight(NousEntity, LightEntity):
    _attr_name = None  # the device's main feature: entity is named after the device
    _attr_supported_color_modes = {ColorMode.COLOR_TEMP, ColorMode.HS}
    _attr_min_color_temp_kelvin = BULB_MIN_KELVIN
    _attr_max_color_temp_kelvin = BULB_MAX_KELVIN

    def __init__(self, coordinator: NousCoordinator) -> None:
        super().__init__(coordinator, "light")

    @property
    def _bulb(self) -> BulbState:
        data = self.coordinator.data
        return BulbState() if data is None else BulbState.from_dps(data.dps)

    @property
    def is_on(self) -> bool | None:
        return self._bulb.is_on

    @property
    def color_mode(self) -> ColorMode:
        # white → colour temperature; colour, and scene/music (E29) → HS with the last known colour.
        return ColorMode.COLOR_TEMP if self._bulb.mode == MODE_WHITE else ColorMode.HS

    @property
    def brightness(self) -> int | None:
        return self._bulb.brightness

    @property
    def color_temp_kelvin(self) -> int | None:
        return self._bulb.color_temp_kelvin

    @property
    def hs_color(self) -> tuple[float, float] | None:
        return self._bulb.hs_color

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The bulb's own mode (white / colour / scene / music): HA has no colour mode for scenes (E29)."""
        return {ATTR_BULB_MODE: self._bulb.mode}

    async def async_turn_on(self, **kwargs: Any) -> None:
        data = self.coordinator.data
        command = bulb_turn_on_command(
            {} if data is None else data.dps,
            brightness=kwargs.get(ATTR_BRIGHTNESS),
            color_temp_kelvin=kwargs.get(ATTR_COLOR_TEMP_KELVIN),
            hs_color=kwargs.get(ATTR_HS_COLOR),
        )
        if command:
            await self.coordinator.async_set_dps(command)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_dps({DP_LIGHT_ON: False})
