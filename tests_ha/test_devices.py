"""Device profiles (devices.py): pure, no HA instance."""

from __future__ import annotations

import pytest

from custom_components.nous.devices import (
    BULB_P4,
    SOCKET_A1,
    DeviceType,
    profile_for_category,
    profile_for_type,
)

# The DPs each device reported in its first local status (docs/devices/a1-socket.md, docs/devices/p4-bulb.md).
A1_STATUS = {"1", "2", "4", "5", "6", "7"}
P4_STATUS = {"20", "21", "22", "23", "24", "25", "26"}


def test_profiles_match_the_observed_devices():
    assert SOCKET_A1.missing_dps(A1_STATUS) == frozenset()
    assert BULB_P4.missing_dps(P4_STATUS) == frozenset()
    # E30: the wrong type (or a Tuya v1 bulb with DPs 1-5) is detected by the required DPs.
    assert SOCKET_A1.missing_dps(P4_STATUS) == {"1", "4", "5", "6"}
    assert BULB_P4.missing_dps(A1_STATUS) == {"20", "21", "22", "23", "24"}
    assert BULB_P4.missing_dps({"1", "2", "3", "4", "5"})


def test_names_models_and_sessions():
    assert (SOCKET_A1.name, SOCKET_A1.model, SOCKET_A1.local_sessions) == ("NOUS A1", "A1", 1)
    assert (BULB_P4.name, BULB_P4.model, BULB_P4.local_sessions) == ("NOUS P4", "P4", 3)


@pytest.mark.parametrize(
    ("device_type", "profile"),
    [(None, SOCKET_A1), ("socket_a1", SOCKET_A1), ("bulb_p4", BULB_P4), (DeviceType.BULB_P4, BULB_P4)],
)
def test_profile_for_type(device_type, profile):
    assert profile_for_type(device_type) is profile


def test_unknown_type_is_an_error():
    with pytest.raises(ValueError):
        profile_for_type("toaster")


@pytest.mark.parametrize(("category", "profile"), [("cz", SOCKET_A1), ("dj", BULB_P4), ("ccjqr", None), (None, None)])
def test_profile_for_category(category, profile):
    assert profile_for_category(category) is profile
