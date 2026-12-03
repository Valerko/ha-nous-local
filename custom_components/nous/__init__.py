"""NOUS devices (A1 socket, P4 bulb): local-push Home Assistant integration (no cloud at runtime)."""

from __future__ import annotations

from functools import partial

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady

from .connection import NousConnection, make_tinytuya_client
from .const import CONF_DEVICE_ID, CONF_DEVICE_TYPE, CONF_LOCAL_KEY, CONF_PROTOCOL_VERSION, DEFAULT_PROTOCOL_VERSION
from .coordinator import NousCoordinator
from .devices import profile_for_type
from .protocol import ErrorKind

FIRST_STATUS_TIMEOUT_S = 20.0

type NousConfigEntry = ConfigEntry[NousCoordinator]


def platforms_for(entry: ConfigEntry) -> list[Platform]:
    """The platforms of the entry's device type (the socket for entries without a type)."""
    return [Platform(p) for p in profile_for_type(entry.data.get(CONF_DEVICE_TYPE)).platforms]


def _connection_factory(entry: ConfigEntry):
    host = entry.data[CONF_HOST]
    client_factory = partial(
        make_tinytuya_client,
        host,
        entry.data[CONF_DEVICE_ID],
        entry.data[CONF_LOCAL_KEY],
        entry.data.get(CONF_PROTOCOL_VERSION, DEFAULT_PROTOCOL_VERSION),
    )

    def factory(on_dps, on_unavailable, on_auth_failed) -> NousConnection:
        return NousConnection(
            host,
            client_factory,
            on_dps=on_dps,
            on_unavailable=on_unavailable,
            on_auth_failed=on_auth_failed,
        )

    return factory


async def async_setup_entry(hass: HomeAssistant, entry: NousConfigEntry) -> bool:
    coordinator = NousCoordinator(hass, entry, _connection_factory(entry))
    coordinator.start()
    result = await coordinator.async_wait_first_result(FIRST_STATUS_TIMEOUT_S)
    if result is not None:
        await coordinator.async_shutdown()
        if result is ErrorKind.INVALID_AUTH:
            raise ConfigEntryAuthFailed("The Local Key or protocol version was rejected (re-paired device?)")
        if result is ErrorKind.DEVICE_BUSY:
            raise ConfigEntryNotReady("Other local clients hold every connection of the device (close the Tuya app)")
        raise ConfigEntryNotReady(f"Cannot connect to the device ({result})")

    entry.runtime_data = coordinator

    async def _on_stop(_event: Event) -> None:
        await coordinator.async_shutdown()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _on_stop))
    await hass.config_entries.async_forward_entry_setups(entry, platforms_for(entry))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: NousConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, platforms_for(entry))
    if unloaded:
        await entry.runtime_data.async_shutdown()
    return unloaded
