"""Device profiles: what each supported NOUS device type is and needs. Pure, no Home Assistant imports.

Device facts: docs/dp-mapping.md (A1 socket), docs/p4-dp-mapping.md (P4 bulb).
Edge-case IDs refer to docs/ha-integration-plan.md §8 (E27–E34: the bulb).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum


class DeviceType(StrEnum):
    SOCKET_A1 = "socket_a1"
    BULB_P4 = "bulb_p4"


@dataclass(frozen=True, slots=True)
class DeviceProfile:
    type: DeviceType
    category: str  # Tuya category: cz = socket/plug, dj = light
    product_ids: frozenset[str]  # tested products; other products of the category are "untested"
    model: str  # device registry model, and the default device name "NOUS <model>"
    required_dps: frozenset[str]  # must be in the first status, else the device is not this type (E30)
    platforms: tuple[str, ...]  # Home Assistant platform names (values of homeassistant.const.Platform)
    local_sessions: int  # simultaneous local clients the device serves (E1: 1, E27: 3)

    @property
    def name(self) -> str:
        return f"NOUS {self.model}"

    def missing_dps(self, dps: Iterable[str]) -> frozenset[str]:
        return self.required_dps - {str(dp) for dp in dps}


SOCKET_A1 = DeviceProfile(
    type=DeviceType.SOCKET_A1,
    category="cz",
    product_ids=frozenset({"m6ei1t46nqn0p0p9"}),
    model="A1",
    required_dps=frozenset({"1", "4", "5", "6"}),
    platforms=("binary_sensor", "sensor", "switch"),
    local_sessions=1,
)

BULB_P4 = DeviceProfile(
    type=DeviceType.BULB_P4,
    category="dj",
    product_ids=frozenset({"xrwiahe1g51fxihd"}),
    model="P4",
    required_dps=frozenset({"20", "21", "22", "23", "24"}),
    platforms=("light",),
    local_sessions=3,
)

PROFILES: dict[DeviceType, DeviceProfile] = {p.type: p for p in (SOCKET_A1, BULB_P4)}


def profile_for_type(device_type: str | None) -> DeviceProfile:
    """The profile of a config entry. Entries without a type were created for the socket."""
    if device_type is None:
        return SOCKET_A1
    return PROFILES[DeviceType(device_type)]


def profile_for_category(category: str | None) -> DeviceProfile | None:
    """The profile for a cloud-listed device's Tuya category, or None if the category isn't supported."""
    for profile in PROFILES.values():
        if profile.category == category:
            return profile
    return None
