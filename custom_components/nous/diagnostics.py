"""Diagnostics download. The Local Key and the device ID are redacted."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import NousConfigEntry
from .const import CONF_DEVICE_ID, CONF_LOCAL_KEY

TO_REDACT = {CONF_LOCAL_KEY, CONF_DEVICE_ID}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: NousConfigEntry) -> dict[str, Any]:
    coordinator = entry.runtime_data
    data = coordinator.data
    connection = coordinator.connection
    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "available": coordinator.last_update_success,
        "last_error": coordinator.last_error,
        "last_error_message": coordinator.last_error_message,
        "connection": {
            "alive": connection.is_alive,
            "consecutive_failures": connection.failures,
            "auth_failures": connection.auth_failures,
        },
        "auth_failed": coordinator.auth_failed,
        "busy_since": coordinator.busy_since,
        "unavailable_since": coordinator.unavailable_since,
        "raw_dps": None if data is None else data.dps,  # unscaled, as reported (E10 outliers)
        "energy_kwh": coordinator.energy_kwh,
    }
