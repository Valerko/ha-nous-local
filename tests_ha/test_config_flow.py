"""Config flow: user step and its errors, duplicate abort, reauth (E2), reconfigure (E14). No network."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nous.const import CONF_DEVICE_ID, CONF_DEVICE_TYPE, CONF_LOCAL_KEY, CONF_PROTOCOL_VERSION, DOMAIN
from custom_components.nous.devices import BULB_P4, SOCKET_A1, DeviceType
from custom_components.nous.protocol import ErrorKind

from .test_coordinator import ENTRY_DATA

VALIDATE = "custom_components.nous.connection.validate_device"
NEW_KEY = "0123456789abcdef"
USER_INPUT = {
    CONF_HOST: " 192.0.2.1 ",
    CONF_DEVICE_ID: "fake-device-id",
    CONF_LOCAL_KEY: "fedcba9876543210",
    CONF_PROTOCOL_VERSION: "3.3",
}


@pytest.fixture
def mock_setup():
    """Entries 'load' without a connection thread."""
    with (
        patch("custom_components.nous.async_setup_entry", AsyncMock(return_value=True)) as setup,
        patch("custom_components.nous.async_unload_entry", AsyncMock(return_value=True)),
    ):
        yield setup


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    data = {**ENTRY_DATA, CONF_LOCAL_KEY: "fedcba9876543210"}
    entry = MockConfigEntry(domain=DOMAIN, data=data, unique_id=data[CONF_DEVICE_ID], title="NOUS A1 (192.0.2.1)")
    entry.add_to_hass(hass)
    return entry


async def _start_user(hass: HomeAssistant, path: str = "manual"):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "user"
    assert result["menu_options"] == ["cloud", "manual"]
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": path})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == path
    return result


async def test_user_happy_path(hass: HomeAssistant, mock_setup) -> None:
    result = await _start_user(hass)
    with patch(VALIDATE, return_value=None) as validate:
        result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "NOUS A1 (192.0.2.1)"
    assert result["data"] == {**USER_INPUT, CONF_HOST: "192.0.2.1", CONF_DEVICE_TYPE: "socket_a1"}  # trimmed; type defaults to the socket
    assert validate.call_args.kwargs["required_dps"] == SOCKET_A1.required_dps
    assert result["result"].unique_id == "fake-device-id"
    assert validate.call_args.args[0] == "192.0.2.1"
    assert mock_setup.called


@pytest.mark.parametrize(
    ("validate_result", "error"),
    [
        ({"return_value": ErrorKind.CANNOT_CONNECT}, "cannot_connect"),  # E4, E15
        ({"return_value": ErrorKind.DEVICE_BUSY}, "device_busy"),  # E1
        ({"return_value": ErrorKind.INVALID_AUTH}, "invalid_auth"),  # E2, E3
        ({"return_value": ErrorKind.UNKNOWN}, "unknown"),
        ({"side_effect": RuntimeError("boom")}, "unknown"),
    ],
)
async def test_user_errors_then_recover(hass: HomeAssistant, mock_setup, validate_result, error) -> None:
    result = await _start_user(hass)
    with patch(VALIDATE, **validate_result):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    with patch(VALIDATE, return_value=None):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_form_does_not_echo_the_local_key(hass: HomeAssistant, mock_setup) -> None:
    result = await _start_user(hass)
    with patch(VALIDATE, return_value=ErrorKind.INVALID_AUTH):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    defaults = {str(k.schema): k.default for k in result["data_schema"].schema}
    assert defaults[CONF_HOST]() == "192.0.2.1"
    assert not callable(defaults[CONF_LOCAL_KEY])  # vol.UNDEFINED: no default, the key is never sent back


async def test_user_rejects_bad_key_length_without_connecting(hass: HomeAssistant, mock_setup) -> None:
    result = await _start_user(hass)
    with patch(VALIDATE) as validate:
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {**USER_INPUT, CONF_LOCAL_KEY: "short"})
    assert result["errors"] == {"base": "invalid_key_format"}
    validate.assert_not_called()


async def test_duplicate_device_aborts(hass: HomeAssistant, mock_setup, entry) -> None:
    result = await _start_user(hass)
    with patch(VALIDATE) as validate:
        result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    validate.assert_not_called()


async def test_reauth_updates_key_and_reloads(hass: HomeAssistant, mock_setup, entry) -> None:
    """E2: only the new Local Key (and optionally the version) is asked for."""
    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reauth"
    assert result["description_placeholders"][CONF_HOST] == "192.0.2.1"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "reauth_confirm"})
    assert result["step_id"] == "reauth_confirm"

    with patch(VALIDATE, return_value=ErrorKind.INVALID_AUTH):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_LOCAL_KEY: NEW_KEY, CONF_PROTOCOL_VERSION: "3.3"}
        )
    assert result["errors"] == {"base": "invalid_auth"}

    with patch(VALIDATE, return_value=None):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_LOCAL_KEY: f" {NEW_KEY} ", CONF_PROTOCOL_VERSION: "3.3"}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_LOCAL_KEY] == NEW_KEY
    assert entry.data[CONF_DEVICE_ID] == "fake-device-id"
    assert entry.data[CONF_HOST] == "192.0.2.1"


async def test_reconfigure_changes_host(hass: HomeAssistant, mock_setup, entry) -> None:
    """E14: new IP. The loaded entry is unloaded first so it does not hold the slot (E23)."""
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    result = await entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"

    seen_states: list[ConfigEntryState] = []

    def validate(host, factory, **kwargs):
        seen_states.append(entry.state)
        return None

    with patch(VALIDATE, side_effect=validate):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.77", CONF_PROTOCOL_VERSION: "3.3"}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert seen_states == [ConfigEntryState.NOT_LOADED]
    assert entry.data[CONF_HOST] == "192.0.2.77"
    assert entry.data[CONF_LOCAL_KEY] == "fedcba9876543210"
    assert entry.state is ConfigEntryState.LOADED


async def test_reconfigure_error_reloads_old_settings(hass: HomeAssistant, mock_setup, entry) -> None:
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    result = await entry.start_reconfigure_flow(hass)
    with patch(VALIDATE, return_value=ErrorKind.CANNOT_CONNECT):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.77", CONF_PROTOCOL_VERSION: "3.3"}
        )
        await hass.async_block_till_done()
    assert result["errors"] == {"base": "cannot_connect"}
    assert entry.data[CONF_HOST] == "192.0.2.1"
    assert entry.state is ConfigEntryState.LOADED


# -- translations ------------------------------------------------------------------------------

COMPONENT = Path(__file__).resolve().parent.parent / "custom_components" / DOMAIN


def test_translations_match_strings_and_cover_every_error() -> None:
    strings = json.loads((COMPONENT / "strings.json").read_text())
    assert json.loads((COMPONENT / "translations" / "en.json").read_text()) == strings
    errors = strings["config"]["error"]
    assert {kind.value for kind in ErrorKind} <= set(errors)
    assert "invalid_key_format" in errors
    assert "device_busy" in strings["issues"]


# -- device type (B2) --------------------------------------------------------------------------


async def test_manual_setup_of_a_bulb(hass: HomeAssistant, mock_setup) -> None:
    result = await _start_user(hass)
    with patch(VALIDATE, return_value=None) as validate:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**USER_INPUT, CONF_DEVICE_ID: "bulb-id", CONF_DEVICE_TYPE: "bulb_p4"}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "NOUS P4 (192.0.2.1)"
    assert result["data"][CONF_DEVICE_TYPE] == "bulb_p4"
    assert validate.call_args.kwargs["required_dps"] == BULB_P4.required_dps


async def test_manual_wrong_type_shows_unsupported_and_keeps_input(hass: HomeAssistant, mock_setup) -> None:
    result = await _start_user(hass)
    with patch(VALIDATE, return_value=ErrorKind.UNSUPPORTED_DEVICE):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**USER_INPUT, CONF_DEVICE_TYPE: "bulb_p4"}
        )
    assert result["errors"] == {"base": "unsupported_device"}
    defaults = {str(k.schema): k.default for k in result["data_schema"].schema}
    assert defaults[CONF_DEVICE_TYPE]() == "bulb_p4"
    assert not callable(defaults[CONF_LOCAL_KEY])  # the key is never pre-filled


def test_every_error_kind_has_a_text() -> None:
    strings = json.loads((Path(__file__).parents[1] / "custom_components/nous/strings.json").read_text())
    assert {k.value for k in ErrorKind} <= set(strings["config"]["error"])
    assert set(strings["selector"]["device_type"]["options"]) == {t.value for t in DeviceType}
