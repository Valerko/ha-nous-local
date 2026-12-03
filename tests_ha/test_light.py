"""P4 bulb: codecs, the turn_on command builder, and the light entity through the real entry and thread."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest
from homeassistant.components.light import ColorMode
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nous.const import CONF_DEVICE_ID, CONF_DEVICE_TYPE, DOMAIN
from custom_components.nous.protocol import (
    BulbState,
    TcpProbe,
    brightness_to_level,
    bulb_turn_on_command,
    format_hsv,
    kelvin_to_temp,
    level_to_brightness,
    parse_hsv,
    temp_to_kelvin,
)

from .fakes import FakeClient
from .test_coordinator import ENTRY_DATA

# The bulb's real first status (docs/devices/p4-bulb.md), turned on.
BULB = {"20": True, "21": "colour", "22": 550, "23": 0, "24": "016403e803e8", "25": "000e0d0000000000000000c80000", "26": 0}
WHITE = {**BULB, "21": "white"}
BULB_ID = "fake-bulb-id"

# -- codecs (E31, E32) --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "hsv"),
    [
        ("016403e803e8", (356, 1000, 1000)),  # first status: red
        ("007103e803e8", (113, 1000, 1000)),  # app: green
        ("00eb03e801f4", (235, 1000, 500)),  # app: blue at ~50 %
        ("00eb015e01f4", (235, 350, 500)),  # app: saturation 35 %
    ],
)
def test_hsv_round_trip_with_recorded_values(raw, hsv):
    assert parse_hsv(raw) == hsv
    assert format_hsv(*hsv) == raw


@pytest.mark.parametrize("raw", [None, "", "016403e803e", "zz6403e803e8", "0fff03e803e8", 42])
def test_malformed_hsv_is_none(raw):
    assert parse_hsv(raw) is None


def test_hue_wraps_and_levels_clamp():
    assert format_hsv(360, 1000, 1000) == "000003e803e8"
    assert format_hsv(10, 2000, -5) == "000a03e80000"


def test_brightness_scale():
    assert (level_to_brightness(10), level_to_brightness(1000)) == (1, 255)
    assert (brightness_to_level(1), brightness_to_level(255)) == (10, 1000)
    assert level_to_brightness(0) == 1  # colour v 0: still "on", lowest
    assert level_to_brightness(None) is None and level_to_brightness(True) is None
    for b in range(1, 256):  # HA → bulb → HA is stable
        assert level_to_brightness(brightness_to_level(b)) == b


def test_kelvin_scale():
    """E32: 0 = warm = 2700 K, 1000 = cold = 6500 K (app sequence), linear in between (assumed)."""
    assert (temp_to_kelvin(0), temp_to_kelvin(1000), temp_to_kelvin(500)) == (2700, 6500, 4600)
    assert (kelvin_to_temp(2700), kelvin_to_temp(6500), kelvin_to_temp(2000), kelvin_to_temp(9000)) == (0, 1000, 0, 1000)
    assert temp_to_kelvin("x") is None


def test_state_by_mode():
    white = BulbState.from_dps(WHITE)
    assert (white.is_on, white.mode, white.brightness, white.color_temp_kelvin) == (True, "white", 140, 2700)
    colour = BulbState.from_dps(BULB)
    assert colour.brightness == 255  # v of DP 24, not DP 22 (E31)
    assert colour.hs_color == (356.0, 100.0)
    scene = BulbState.from_dps({**BULB, "21": "scene"})
    assert scene.mode == "scene" and scene.hs_color == (356.0, 100.0)  # E29: last known colour
    assert BulbState.from_dps({}) == BulbState()


# -- the turn_on command (one write, E29, E31) --------------------------------------------------

OFF_WHITE = {**WHITE, "20": False}


@pytest.mark.parametrize(
    ("dps", "kwargs", "command"),
    [
        (OFF_WHITE, {}, {"20": True}),
        (WHITE, {}, {}),  # already on, nothing requested: nothing to send
        (OFF_WHITE, {"brightness": 255}, {"20": True, "22": 1000}),
        (WHITE, {"brightness": 1}, {"22": 10}),
        (BULB, {"brightness": 128}, {"24": "016403e801f9"}),  # colour mode: v of DP 24 (E31)
        ({**BULB, "21": "scene"}, {"brightness": 128}, {"21": "white", "22": 505}),  # E29: like the app
        (BULB, {"color_temp_kelvin": 6500}, {"21": "white", "23": 1000}),
        (WHITE, {"color_temp_kelvin": 2700, "brightness": 255}, {"22": 1000}),  # already 2700 K (E35)
        (OFF_WHITE, {"hs_color": (120, 100)}, {"20": True, "21": "colour", "24": "007803e803e8"}),
        (WHITE, {"hs_color": (235, 35), "brightness": 128}, {"21": "colour", "24": "00eb015e01f9"}),
        (BULB, {"hs_color": (235, 50)}, {"24": "00eb01f403e8"}),  # keeps the current v
        ({**WHITE, "24": "garbage"}, {"hs_color": (0, 100)}, {"21": "colour", "24": "000003e803e8"}),  # no usable v: full
        # E35 (live 2026-12-03): the bulb pushes only changed DPs, so unchanged values are not sent.
        ({**WHITE, "23": 1000, "22": 150}, {"color_temp_kelvin": 6500, "brightness": 128}, {"22": 505}),
        ({**WHITE, "22": 1000}, {"brightness": 255}, {}),
        ({**BULB, "24": "007803e803e8"}, {"hs_color": (120, 100)}, {}),
    ],
)
def test_turn_on_command(dps, kwargs, command):
    assert bulb_turn_on_command(dps, **kwargs) == command


# -- the light entity ---------------------------------------------------------------------------


@pytest.fixture
async def bulb(hass: HomeAssistant):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={**ENTRY_DATA, CONF_DEVICE_ID: BULB_ID, CONF_DEVICE_TYPE: "bulb_p4"},
        unique_id=BULB_ID,
        title="NOUS P4 (192.0.2.1)",
    )
    entry.add_to_hass(hass)
    client = FakeClient(statuses=[{"dps": dict(BULB)}])
    with (
        patch("custom_components.nous.make_tinytuya_client", lambda *args: client),
        patch("custom_components.nous.connection.probe_tcp", lambda *args: TcpProbe.ACCEPTED),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        yield client
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


def light_id(hass: HomeAssistant) -> str:
    eid = er.async_get(hass).async_get_entity_id("light", DOMAIN, f"{BULB_ID}_light")
    assert eid is not None
    return eid


async def settle(hass: HomeAssistant, predicate) -> None:
    """Pushes come from the worker thread: wait for the state machine, bounded."""
    for _ in range(200):
        await hass.async_block_till_done()
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("state did not settle")


async def test_bulb_entry_has_only_a_light(hass: HomeAssistant, bulb) -> None:
    eid = light_id(hass)
    assert eid == "light.nous_p4"
    entry_id = hass.config_entries.async_entries(DOMAIN)[0].entry_id
    entities = er.async_entries_for_config_entry(er.async_get(hass), entry_id)
    assert [e.domain for e in entities] == ["light"]
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, BULB_ID), entry_id)
    assert (device.name, device.model, device.manufacturer) == ("NOUS P4", "P4", "NOUS")
    state = hass.states.get(eid)
    assert state.state == STATE_ON
    assert state.attributes["color_mode"] == ColorMode.HS
    assert state.attributes["hs_color"] == (356.0, 100.0)
    assert state.attributes["brightness"] == 255
    assert state.attributes["bulb_mode"] == "colour"
    assert (state.attributes["min_color_temp_kelvin"], state.attributes["max_color_temp_kelvin"]) == (2700, 6500)
    assert bulb.writes == []  # setting up never writes


async def test_turn_on_white_is_one_write_and_follows_confirmation(hass: HomeAssistant, bulb) -> None:
    eid = light_id(hass)
    await hass.services.async_call(
        "light", "turn_on", {"entity_id": eid, "color_temp_kelvin": 6500, "brightness": 128}, blocking=True
    )
    assert bulb.writes == [("set_multiple_values", ({"21": "white", "23": 1000, "22": 505},), {"nowait": True})]
    await settle(hass, lambda: hass.states.get(eid).attributes.get("color_mode") == ColorMode.COLOR_TEMP)
    state = hass.states.get(eid)
    assert (state.attributes["color_temp_kelvin"], state.attributes["brightness"]) == (6500, 128)


async def test_turn_off_and_not_optimistic(hass: HomeAssistant, bulb) -> None:
    eid = light_id(hass)
    bulb.confirm_writes = False
    await hass.services.async_call("light", "turn_off", {"entity_id": eid}, blocking=True)
    assert bulb.writes == [("set_value", (20, False), {"nowait": True})]
    await asyncio.sleep(0.2)
    await hass.async_block_till_done()
    assert hass.states.get(eid).state == STATE_ON  # E18: no confirmation, no change
    bulb.pushes.append({"dps": {"20": False}})
    await settle(hass, lambda: hass.states.get(eid).state == STATE_OFF)


async def test_app_changes_show_up(hass: HomeAssistant, bulb) -> None:
    """Pushes as recorded in the app sequence (2026-12-03) update the entity."""
    eid = light_id(hass)
    bulb.pushes.extend([{"dps": {"21": "white"}}, {"dps": {"22": 10}}, {"dps": {"23": 1000}}])
    await settle(hass, lambda: hass.states.get(eid).attributes.get("color_temp_kelvin") == 6500)
    state = hass.states.get(eid)
    assert (state.attributes["color_mode"], state.attributes["brightness"], state.attributes["bulb_mode"]) == (
        ColorMode.COLOR_TEMP, 1, "white"
    )
    assert bulb.writes == []


def test_colour_commands_never_carry_white_dps():
    """E37 (live): writing DP 22/23 switches the bulb to white even in a message that sets 21: colour.
    So no command that selects or keeps colour mode may contain DP 22 or 23."""
    starts = [WHITE, BULB, OFF_WHITE, {**BULB, "21": "scene"}, {**BULB, "20": False}, {}]
    requests = [
        {"hs_color": (h, s), **({"brightness": b} if b else {})}
        for h in (0, 120, 359) for s in (0, 50, 100) for b in (None, 1, 128, 255)
    ] + [{"brightness": b} for b in (1, 128, 255)] + [{}]
    for dps in starts:
        for kwargs in requests:
            command = bulb_turn_on_command(dps, **kwargs)
            ends_in_colour = command.get("21", dps.get("21")) == "colour"
            if ends_in_colour:
                assert not {"22", "23"} & set(command), (dps, kwargs, command)
