"""Cloud key lookup (cloud.py) and the config-flow cloud paths. TinyTuya's Cloud is faked: no network."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant import config_entries
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nous import cloud
from custom_components.nous.cloud import (
    CloudAuthError,
    CloudConnectError,
    NoDevicesError,
    fetch_devices,
)
from custom_components.nous.const import CONF_DEVICE_ID, CONF_DEVICE_TYPE, CONF_LOCAL_KEY, CONF_PROTOCOL_VERSION, DOMAIN
from custom_components.nous.devices import BULB_P4, SOCKET_A1, DeviceType
from custom_components.nous.protocol import ErrorKind

from .test_config_flow import VALIDATE, entry, mock_setup  # noqa: F401  (fixtures)

SECRET = "cloud-secret-value-0123456789abcd"
ACCESS_ID = "cloud-access-id-xyz"
CLOUD_INPUT = {"cloud_region": "eu", "access_id": f" {ACCESS_ID} ", "access_secret": SECRET}

NOUS = {
    "id": "fake-device-id",
    "name": "Living room plug",
    "category": "cz",
    "product_id": next(iter(SOCKET_A1.product_ids)),
    "product_name": "NOUS A1",
    "mac": "aa:bb:cc:dd:ee:ff",
    "key": "fedcba9876543210",
}
OTHER_PLUG = {**NOUS, "id": "other-plug", "name": "Another plug", "product_id": "zzz", "product_name": "Plug", "key": "k" * 16}
VACUUM = {"id": "vacuum", "name": "Robot", "category": "ccjqr", "product_id": "p", "key": "v" * 16}
BULB = {
    "id": "fake-bulb-id",
    "name": "Lamp",
    "category": "dj",
    "product_id": next(iter(BULB_P4.product_ids)),
    "product_name": "Smart bulb P4",
    "mac": "",
    "key": "b" * 16,
}
OTHER_LIGHT = {**BULB, "id": "other-light", "name": "Strip", "product_id": "yyy", "product_name": "LED strip", "key": "s" * 16}


class FakeCloud:
    def __init__(self, devices: Any = None, token: str | None = "token", error: Any = None) -> None:
        self.devices = devices if devices is not None else [VACUUM, OTHER_PLUG, NOUS]
        self.token = token
        self.error = error
        self.calls: list[tuple[str, str, str]] = []

    def factory(self, region: str, key: str, secret: str) -> FakeCloud:
        self.calls.append((region, key, secret))
        return self

    def getdevices(self) -> Any:
        if isinstance(self.devices, BaseException):
            raise self.devices
        return self.devices


# -- fetch_devices -----------------------------------------------------------------------------


def test_fetch_returns_only_sockets_nous_first():
    fake = FakeCloud()
    devices = fetch_devices("eu", ACCESS_ID, SECRET, cloud_factory=fake.factory)
    assert [d.device_id for d in devices] == ["fake-device-id", "other-plug"]  # vacuum (ccjqr) dropped
    assert devices[0].is_tested and devices[0].local_key == NOUS["key"]
    assert devices[0].device_type is DeviceType.SOCKET_A1
    assert devices[0].label == "Living room plug (NOUS A1), MAC aa:bb:cc:dd:ee:ff"
    assert devices[1].label == "Another plug (Plug), untested, MAC aa:bb:cc:dd:ee:ff"
    assert NOUS["key"] not in repr(devices[0])
    assert fake.calls == [("eu", ACCESS_ID, SECRET)]


def test_fetch_wrong_secret_is_auth_error():
    fake = FakeCloud(token=None, error={"Err": "911", "Payload": "Cloud _gettoken() failed: 'sign invalid'"})
    with pytest.raises(CloudAuthError) as err:
        fetch_devices("eu", ACCESS_ID, SECRET, cloud_factory=fake.factory)
    assert SECRET not in str(err.value) and ACCESS_ID not in str(err.value)


def test_fetch_no_response_is_connect_error():
    fake = FakeCloud(token=None, error={"Err": "911", "Payload": "Cloud _gettoken() failed: 'no response'"})
    with pytest.raises(CloudConnectError):
        fetch_devices("eu", ACCESS_ID, SECRET, cloud_factory=fake.factory)


def test_fetch_network_exception_is_connect_error():
    def boom(*args):
        raise ConnectionError("dns failure")

    with pytest.raises(CloudConnectError):
        fetch_devices("eu", ACCESS_ID, SECRET, cloud_factory=boom)


@pytest.mark.parametrize("devices", [[], [VACUUM]])
def test_fetch_without_sockets(devices):
    """A wrong data center still gets a token (seen live), but lists nothing."""
    with pytest.raises(NoDevicesError):
        fetch_devices("us", ACCESS_ID, SECRET, cloud_factory=FakeCloud(devices=devices).factory)


def test_fetch_device_list_error():
    fake = FakeCloud(devices={"Err": "910", "Error": "Unable to get device list"})
    with pytest.raises(CloudConnectError):
        fetch_devices("eu", ACCESS_ID, SECRET, cloud_factory=fake.factory)


@pytest.mark.parametrize(("key", "secret"), [("", SECRET), (ACCESS_ID, "")])
def test_fetch_never_falls_back_to_a_config_file(key, secret):
    """TinyTuya would read tinytuya.json from the working directory when key/secret are empty."""
    fake = FakeCloud()
    with pytest.raises(CloudAuthError):
        fetch_devices("eu", key, secret, cloud_factory=fake.factory)
    assert fake.calls == []


# -- config flow: cloud path -------------------------------------------------------------------


def _patch_cloud(fake: FakeCloud):
    real = cloud.fetch_devices
    return patch.object(cloud, "fetch_devices", lambda *a: real(*a, cloud_factory=fake.factory))


async def _start_cloud(hass: HomeAssistant):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "cloud"})
    assert result["step_id"] == "cloud"
    assert result["description_placeholders"] == {"tuya_iot_url": "https://iot.tuya.com"}
    return result


async def test_cloud_setup_happy_path(hass: HomeAssistant, mock_setup) -> None:
    fake = FakeCloud()
    result = await _start_cloud(hass)
    with _patch_cloud(fake):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], CLOUD_INPUT)
    assert result["step_id"] == "cloud_device"
    assert result["description_placeholders"] == {"count": "2"}
    assert fake.calls == [("eu", ACCESS_ID, SECRET)]  # trimmed

    with patch(VALIDATE, return_value=None) as validate:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"cloud_device": "fake-device-id", CONF_HOST: " 192.0.2.1 ", CONF_PROTOCOL_VERSION: "3.3"}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_HOST: "192.0.2.1",
        CONF_DEVICE_ID: "fake-device-id",
        CONF_LOCAL_KEY: NOUS["key"],
        CONF_PROTOCOL_VERSION: "3.3",
        CONF_DEVICE_TYPE: "socket_a1",
    }
    assert result["title"] == "NOUS A1 (192.0.2.1)"
    assert validate.call_args.args[0] == "192.0.2.1"
    # The cloud credentials are not stored anywhere in the entry.
    stored = json.dumps({"data": dict(result["result"].data), "options": dict(result["result"].options)})
    assert SECRET not in stored and ACCESS_ID not in stored


async def test_cloud_device_validation_error_keeps_choice(hass: HomeAssistant, mock_setup) -> None:
    result = await _start_cloud(hass)
    with _patch_cloud(FakeCloud()):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], CLOUD_INPUT)
    user = {"cloud_device": "fake-device-id", CONF_HOST: "192.0.2.9", CONF_PROTOCOL_VERSION: "3.3"}
    with patch(VALIDATE, return_value=ErrorKind.CANNOT_CONNECT):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], user)
    assert result["step_id"] == "cloud_device"
    assert result["errors"] == {"base": "cannot_connect"}
    with patch(VALIDATE, return_value=None):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {**user, CONF_HOST: "192.0.2.1"})
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("fake", "error"),
    [
        (FakeCloud(token=None, error={"Err": "911", "Payload": "'sign invalid'"}), "cloud_auth"),
        (FakeCloud(token=None, error={"Err": "911", "Payload": "'no response'"}), "cloud_connect"),
        (FakeCloud(devices=[VACUUM]), "cloud_no_devices"),
    ],
)
async def test_cloud_errors_do_not_echo_the_secret(hass: HomeAssistant, mock_setup, fake, error) -> None:
    result = await _start_cloud(hass)
    with _patch_cloud(fake):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], CLOUD_INPUT)
    assert result["step_id"] == "cloud"
    assert result["errors"] == {"base": error}
    defaults = {str(k.schema): k.default for k in result["data_schema"].schema}
    assert defaults["cloud_region"]() == "eu"
    assert not callable(defaults["access_secret"])  # never pre-filled


async def test_cloud_setup_of_configured_socket_aborts(hass: HomeAssistant, mock_setup, entry) -> None:
    result = await _start_cloud(hass)
    with _patch_cloud(FakeCloud()):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], CLOUD_INPUT)
    with patch(VALIDATE) as validate:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"cloud_device": "fake-device-id", CONF_HOST: "192.0.2.1", CONF_PROTOCOL_VERSION: "3.3"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    validate.assert_not_called()


# -- reauth via the cloud (E2) -----------------------------------------------------------------


async def _start_reauth_cloud(hass: HomeAssistant, entry):
    result = await entry.start_reauth_flow(hass)
    assert result["menu_options"] == ["reauth_cloud", "reauth_confirm"]
    return await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "reauth_cloud"})


async def test_reauth_from_cloud_updates_key(hass: HomeAssistant, mock_setup, entry) -> None:
    rotated = {**NOUS, "key": "0123456789abcdef"}
    result = await _start_reauth_cloud(hass, entry)
    with _patch_cloud(FakeCloud(devices=[rotated])), patch(VALIDATE, return_value=None) as validate:
        result = await hass.config_entries.flow.async_configure(result["flow_id"], CLOUD_INPUT)
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_LOCAL_KEY] == "0123456789abcdef"
    assert entry.data[CONF_HOST] == "192.0.2.1"
    assert validate.called
    assert SECRET not in json.dumps(dict(entry.data))


async def test_reauth_from_cloud_device_missing(hass: HomeAssistant, mock_setup, entry) -> None:
    result = await _start_reauth_cloud(hass, entry)
    with _patch_cloud(FakeCloud(devices=[OTHER_PLUG])):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], CLOUD_INPUT)
    assert result["errors"] == {"base": "cloud_device_not_found"}
    assert entry.data[CONF_LOCAL_KEY] == "fedcba9876543210"


async def test_reauth_from_cloud_key_still_rejected(hass: HomeAssistant, mock_setup, entry) -> None:
    """The cloud key may lag a fresh re-pair: the local check still decides."""
    result = await _start_reauth_cloud(hass, entry)
    with _patch_cloud(FakeCloud(devices=[NOUS])), patch(VALIDATE, return_value=ErrorKind.INVALID_AUTH):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], CLOUD_INPUT)
    assert result["errors"] == {"base": "invalid_auth"}


# -- bulbs (B2) --------------------------------------------------------------------------------


def test_fetch_lists_sockets_and_lights_tested_first():
    fake = FakeCloud(devices=[OTHER_LIGHT, VACUUM, OTHER_PLUG, BULB, NOUS])
    devices = fetch_devices("eu", ACCESS_ID, SECRET, cloud_factory=fake.factory)
    assert [(d.device_id, d.device_type, d.is_tested) for d in devices] == [
        ("fake-bulb-id", DeviceType.BULB_P4, True),
        ("fake-device-id", DeviceType.SOCKET_A1, True),
        ("other-light", DeviceType.BULB_P4, False),
        ("other-plug", DeviceType.SOCKET_A1, False),
    ]
    assert devices[0].label == "Lamp (Smart bulb P4)"
    assert devices[2].label == "Strip (LED strip), untested"


def test_fetch_only_lights_is_fine():
    devices = fetch_devices("eu", ACCESS_ID, SECRET, cloud_factory=FakeCloud(devices=[BULB]).factory)
    assert [d.device_id for d in devices] == ["fake-bulb-id"]


async def test_cloud_setup_of_a_bulb(hass: HomeAssistant, mock_setup) -> None:
    result = await _start_cloud(hass)
    with _patch_cloud(FakeCloud(devices=[NOUS, BULB])):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], CLOUD_INPUT)
    options = result["data_schema"].schema["cloud_device"].config["options"]
    assert [o["value"] for o in options] == ["fake-bulb-id", "fake-device-id"]
    with patch(VALIDATE, return_value=None) as validate:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"cloud_device": "fake-bulb-id", CONF_HOST: "192.0.2.2", CONF_PROTOCOL_VERSION: "3.3"}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "NOUS P4 (192.0.2.2)"
    assert result["data"][CONF_DEVICE_TYPE] == "bulb_p4"
    assert result["data"][CONF_LOCAL_KEY] == BULB["key"]
    assert validate.call_args.kwargs["required_dps"] == BULB_P4.required_dps


async def test_cloud_device_of_the_wrong_kind_is_rejected(hass: HomeAssistant, mock_setup) -> None:
    """E30: an untested light that reports another DP layout → unsupported_device, the form stays."""
    result = await _start_cloud(hass)
    with _patch_cloud(FakeCloud(devices=[OTHER_LIGHT])):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], CLOUD_INPUT)
    with patch(VALIDATE, return_value=ErrorKind.UNSUPPORTED_DEVICE):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"cloud_device": "other-light", CONF_HOST: "192.0.2.3", CONF_PROTOCOL_VERSION: "3.3"}
        )
    assert result["step_id"] == "cloud_device"
    assert result["errors"] == {"base": "unsupported_device"}


async def test_reauth_of_a_bulb_checks_bulb_dps(hass: HomeAssistant, mock_setup) -> None:
    data = {CONF_HOST: "192.0.2.2", CONF_DEVICE_ID: "fake-bulb-id", CONF_LOCAL_KEY: "x" * 16, CONF_PROTOCOL_VERSION: "3.3", CONF_DEVICE_TYPE: "bulb_p4"}
    bulb_entry = MockConfigEntry(domain=DOMAIN, data=data, unique_id="fake-bulb-id", title="NOUS P4 (192.0.2.2)")
    bulb_entry.add_to_hass(hass)
    result = await _start_reauth_cloud(hass, bulb_entry)
    with _patch_cloud(FakeCloud(devices=[NOUS, BULB])), patch(VALIDATE, return_value=None) as validate:
        result = await hass.config_entries.flow.async_configure(result["flow_id"], CLOUD_INPUT)
        await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert bulb_entry.data[CONF_LOCAL_KEY] == BULB["key"]
    assert bulb_entry.data[CONF_DEVICE_TYPE] == "bulb_p4"
    assert validate.call_args.kwargs["required_dps"] == BULB_P4.required_dps
