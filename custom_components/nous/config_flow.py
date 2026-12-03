"""Config flow for NOUS devices: user setup, reauth (new Local Key, E2) and reconfigure (host/version, E14).

The Local Key can be typed in, or fetched once from the Tuya cloud (`cloud.py`). The cloud
Access ID / Secret are used for that one call and are never stored.

Each entry stores its device type (`devices.py`); validation checks that the device reports the
type's required DPs (E30).

Edge-case IDs refer to docs/ha-integration-plan.md §8.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from functools import partial
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState, ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from . import cloud, connection
from .cloud import CLOUD_REGIONS, CloudAuthError, CloudConnectError, CloudDevice, CloudError, NoDevicesError
from .const import (
    CONF_DEVICE_ID,
    CONF_DEVICE_TYPE,
    CONF_LOCAL_KEY,
    CONF_PROTOCOL_VERSION,
    DEFAULT_PROTOCOL_VERSION,
    DOMAIN,
    PROTOCOL_VERSIONS,
)
from .devices import DeviceType, profile_for_type
from .protocol import ErrorKind

_LOGGER = logging.getLogger(__name__)

LOCAL_KEY_LENGTH = 16  # Tuya Local Keys are 16 characters

_VERSION_SELECTOR = SelectSelector(
    SelectSelectorConfig(options=list(PROTOCOL_VERSIONS), mode=SelectSelectorMode.DROPDOWN)
)
_PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
_DEVICE_TYPE_SELECTOR = SelectSelector(
    SelectSelectorConfig(
        options=[t.value for t in DeviceType], mode=SelectSelectorMode.LIST, translation_key=CONF_DEVICE_TYPE
    )
)


def _user_schema(defaults: Mapping[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(
                CONF_DEVICE_TYPE, default=defaults.get(CONF_DEVICE_TYPE, DeviceType.SOCKET_A1.value)
            ): _DEVICE_TYPE_SELECTOR,
            vol.Required(CONF_HOST, default=defaults.get(CONF_HOST, vol.UNDEFINED)): str,
            vol.Required(CONF_DEVICE_ID, default=defaults.get(CONF_DEVICE_ID, vol.UNDEFINED)): str,
            vol.Required(CONF_LOCAL_KEY): _PASSWORD,
            vol.Required(
                CONF_PROTOCOL_VERSION, default=defaults.get(CONF_PROTOCOL_VERSION, DEFAULT_PROTOCOL_VERSION)
            ): _VERSION_SELECTOR,
        }
    )


CONF_CLOUD_REGION = "cloud_region"
CONF_CLOUD_ACCESS_ID = "access_id"
CONF_CLOUD_ACCESS_SECRET = "access_secret"
CONF_CLOUD_DEVICE = "cloud_device"
TUYA_IOT_URL = "https://iot.tuya.com"
_CLOUD_PLACEHOLDERS = {"tuya_iot_url": TUYA_IOT_URL}  # hassfest: no URLs in strings

_REGION_SELECTOR = SelectSelector(
    SelectSelectorConfig(
        options=[{"value": code, "label": f"{name} ({code})"} for code, name in CLOUD_REGIONS.items()],
        mode=SelectSelectorMode.DROPDOWN,
    )
)


def _cloud_schema(defaults: Mapping[str, Any]) -> vol.Schema:
    """The secret is never pre-filled."""
    return vol.Schema(
        {
            vol.Required(CONF_CLOUD_REGION, default=defaults.get(CONF_CLOUD_REGION, "eu")): _REGION_SELECTOR,
            vol.Required(CONF_CLOUD_ACCESS_ID, default=defaults.get(CONF_CLOUD_ACCESS_ID, vol.UNDEFINED)): str,
            vol.Required(CONF_CLOUD_ACCESS_SECRET): _PASSWORD,
        }
    )


def _clean(data: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value.strip() if isinstance(value, str) else value for key, value in data.items()}


class NousConfigFlow(ConfigFlow, domain=DOMAIN):
    """One config entry per device; the unique ID is the Tuya device ID."""

    VERSION = 1

    def __init__(self) -> None:
        self._cloud_devices: list[CloudDevice] = []

    async def _async_fetch_cloud(self, user_input: Mapping[str, Any]) -> tuple[list[CloudDevice], str | None]:
        """One cloud call in an executor. The secret only lives in this call's arguments."""
        try:
            devices = await self.hass.async_add_executor_job(
                cloud.fetch_devices,
                user_input[CONF_CLOUD_REGION],
                user_input[CONF_CLOUD_ACCESS_ID].strip(),
                user_input[CONF_CLOUD_ACCESS_SECRET].strip(),
            )
        except CloudAuthError:
            return [], "cloud_auth"
        except CloudConnectError:
            return [], "cloud_connect"
        except NoDevicesError:
            return [], "cloud_no_devices"
        except CloudError:
            return [], "unknown"
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Unexpected error during the Tuya cloud lookup")  # no credentials in the traceback args
            return [], "unknown"
        return devices, None

    async def _async_validate(self, data: Mapping[str, Any]) -> str | None:
        """One status read in an executor. Returns an error key for the form, or None."""
        if len(data[CONF_LOCAL_KEY]) != LOCAL_KEY_LENGTH:
            return "invalid_key_format"
        profile = profile_for_type(data.get(CONF_DEVICE_TYPE))
        client_factory = partial(
            connection.make_tinytuya_client,
            data[CONF_HOST],
            data[CONF_DEVICE_ID],
            data[CONF_LOCAL_KEY],
            data[CONF_PROTOCOL_VERSION],
            persist=False,
        )
        try:
            kind = await self.hass.async_add_executor_job(
                partial(connection.validate_device, data[CONF_HOST], client_factory, required_dps=profile.required_dps)
            )
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Unexpected error while validating the NOUS device")
            return ErrorKind.UNKNOWN.value
        return None if kind is None else kind.value

    def _async_create(self, data: dict[str, Any]) -> ConfigFlowResult:
        profile = profile_for_type(data.get(CONF_DEVICE_TYPE))
        return self.async_create_entry(title=f"{profile.name} ({data[CONF_HOST]})", data=data)

    # -- user: choose how to get the Local Key ---------------------------------------------

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="user", menu_options=["cloud", "manual"])

    async def async_step_manual(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            data = _clean(user_input)
            await self.async_set_unique_id(data[CONF_DEVICE_ID])
            self._abort_if_unique_id_configured()
            if (error := await self._async_validate(data)) is None:
                return self._async_create(data)
            errors["base"] = error
        return self.async_show_form(
            step_id="manual", data_schema=_user_schema(_clean(user_input or {})), errors=errors
        )

    # -- user: Local Key from the Tuya cloud -----------------------------------------------

    async def async_step_cloud(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            devices, error = await self._async_fetch_cloud(user_input)
            if error is None:
                self._cloud_devices = devices
                return await self.async_step_cloud_device()
            errors["base"] = error
        return self.async_show_form(
            step_id="cloud",
            data_schema=_cloud_schema(user_input or {}),
            errors=errors,
            description_placeholders=_CLOUD_PLACEHOLDERS,
        )

    async def async_step_cloud_device(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            chosen = next(d for d in self._cloud_devices if d.device_id == user_input[CONF_CLOUD_DEVICE])
            await self.async_set_unique_id(chosen.device_id)
            self._abort_if_unique_id_configured()
            data = {
                CONF_HOST: user_input[CONF_HOST].strip(),
                CONF_DEVICE_ID: chosen.device_id,
                CONF_LOCAL_KEY: chosen.local_key,
                CONF_PROTOCOL_VERSION: user_input[CONF_PROTOCOL_VERSION],
                CONF_DEVICE_TYPE: chosen.device_type.value,
            }
            if (error := await self._async_validate(data)) is None:
                return self._async_create(data)
            errors["base"] = error
        defaults = user_input or {}
        return self.async_show_form(
            step_id="cloud_device",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_CLOUD_DEVICE, default=defaults.get(CONF_CLOUD_DEVICE, self._cloud_devices[0].device_id)
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=[{"value": d.device_id, "label": d.label} for d in self._cloud_devices],
                            mode=SelectSelectorMode.LIST,
                        )
                    ),
                    vol.Required(CONF_HOST, default=defaults.get(CONF_HOST, vol.UNDEFINED)): str,
                    vol.Required(
                        CONF_PROTOCOL_VERSION, default=defaults.get(CONF_PROTOCOL_VERSION, DEFAULT_PROTOCOL_VERSION)
                    ): _VERSION_SELECTOR,
                }
            ),
            errors=errors,
            description_placeholders={"count": str(len(self._cloud_devices))},
        )

    # -- reauth: the Local Key rotated after re-pairing (E2) -------------------------------

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="reauth",
            menu_options=["reauth_cloud", "reauth_confirm"],
            description_placeholders={CONF_HOST: self._get_reauth_entry().data[CONF_HOST]},
        )

    async def async_step_reauth_cloud(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Fetch the rotated key for this entry's device ID from the cloud."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            devices, error = await self._async_fetch_cloud(user_input)
            if error is None:
                match = next((d for d in devices if d.device_id == entry.data[CONF_DEVICE_ID]), None)
                if match is None:
                    error = "cloud_device_not_found"
                else:
                    data = {**entry.data, CONF_LOCAL_KEY: match.local_key}
                    if (error := await self._async_validate(data)) is None:
                        return self.async_update_reload_and_abort(entry, data_updates={CONF_LOCAL_KEY: match.local_key})
            errors["base"] = error
        return self.async_show_form(
            step_id="reauth_cloud",
            data_schema=_cloud_schema(user_input or {}),
            errors=errors,
            description_placeholders=_CLOUD_PLACEHOLDERS,
        )

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {**entry.data, **_clean(user_input)}
            # The entry's thread has stopped after the auth failures, so the slot is free.
            if (error := await self._async_validate(data)) is None:
                return self.async_update_reload_and_abort(entry, data_updates=_clean(user_input))
            errors["base"] = error
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_LOCAL_KEY): _PASSWORD,
                    vol.Required(
                        CONF_PROTOCOL_VERSION,
                        default=entry.data.get(CONF_PROTOCOL_VERSION, DEFAULT_PROTOCOL_VERSION),
                    ): _VERSION_SELECTOR,
                }
            ),
            errors=errors,
            description_placeholders={CONF_HOST: entry.data[CONF_HOST]},
        )

    # -- reconfigure: new IP address or protocol version (E14) -----------------------------

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            updates = _clean(user_input)
            data = {**entry.data, **updates}
            # A loaded entry holds one of the device's local sessions (the socket's only one, E1, E23):
            # release it first, otherwise our own HA could make the validation report "busy".
            was_loaded = entry.state is ConfigEntryState.LOADED
            if was_loaded:
                await self.hass.config_entries.async_unload(entry.entry_id)
            if (error := await self._async_validate(data)) is None:
                return self.async_update_reload_and_abort(entry, data_updates=updates)
            if was_loaded:
                self.hass.config_entries.async_schedule_reload(entry.entry_id)
            errors["base"] = error
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_HOST, default=entry.data[CONF_HOST]): str,
                    vol.Required(
                        CONF_PROTOCOL_VERSION,
                        default=entry.data.get(CONF_PROTOCOL_VERSION, DEFAULT_PROTOCOL_VERSION),
                    ): _VERSION_SELECTOR,
                }
            ),
            errors=errors,
        )
