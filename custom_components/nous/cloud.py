"""One-time Tuya cloud lookup of a device's ID and Local Key, used only by the config flow.

The integration never talks to the cloud at runtime. The cloud credentials (Access ID / Secret) are
used for this single call and are not stored, logged or returned. No Home Assistant imports.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .devices import PROFILES, DeviceType, profile_for_category

_LOGGER = logging.getLogger(__name__)

# Tuya data centers as TinyTuya names them. The region must match the Tuya Smart app account's.
CLOUD_REGIONS: dict[str, str] = {
    "eu": "Central Europe",
    "eu-w": "Western Europe",
    "us": "Western America",
    "us-e": "Eastern America",
    "cn": "China",
    "in": "India",
    "sg": "Singapore",
}


class CloudError(Exception):
    """Base class; str() never contains credentials."""


class CloudAuthError(CloudError):
    """Wrong Access ID / Secret (no token)."""


class CloudConnectError(CloudError):
    """The Tuya cloud could not be reached."""


class NoDevicesError(CloudError):
    """Login worked but no supported device is listed: wrong data center or the app account isn't linked."""


@dataclass(frozen=True, slots=True)
class CloudDevice:
    device_id: str
    name: str
    product_name: str
    product_id: str
    mac: str
    device_type: DeviceType
    local_key: str = field(repr=False)

    @property
    def is_tested(self) -> bool:
        """A product this integration was verified with (the A1 socket, the P4 bulb)."""
        return self.product_id in PROFILES[self.device_type].product_ids

    @property
    def label(self) -> str:
        product = f" ({self.product_name})" if self.product_name else ""
        untested = "" if self.is_tested else ", untested"
        mac = f", MAC {self.mac}" if self.mac else ""
        return f"{self.name or 'Unnamed device'}{product}{untested}{mac}"


def _default_cloud_factory(region: str, api_key: str, api_secret: str) -> Any:
    import tinytuya  # noqa: PLC0415

    return tinytuya.Cloud(apiRegion=region, apiKey=api_key, apiSecret=api_secret)


def fetch_devices(
    region: str,
    api_key: str,
    api_secret: str,
    *,
    cloud_factory: Callable[[str, str, str], Any] = _default_cloud_factory,
) -> list[CloudDevice]:
    """Blocking. The linked app account's devices of a supported category (sockets cz, lights dj),
    tested products first. Raises CloudError."""
    if region not in CLOUD_REGIONS:
        raise CloudError(f"unknown data center {region!r}")
    if not api_key or not api_secret:
        # Never let TinyTuya fall back to a tinytuya.json in the working directory.
        raise CloudAuthError("Access ID and Access Secret are required")
    try:
        cloud = cloud_factory(region, api_key, api_secret)
    except OSError as exc:
        raise CloudConnectError(type(exc).__name__) from None
    error = getattr(cloud, "error", None)
    if not getattr(cloud, "token", None):
        if isinstance(error, Mapping) and "no response" in str(error.get("Payload", "")):
            raise CloudConnectError("no response from the Tuya cloud")
        # 911 with e.g. "sign invalid" (wrong secret) or "clientId is invalid" (wrong Access ID)
        raise CloudAuthError("the Tuya cloud rejected the Access ID / Secret")
    try:
        devices = cloud.getdevices()
    except OSError as exc:
        raise CloudConnectError(type(exc).__name__) from None
    if isinstance(devices, Mapping):  # TinyTuya error_json
        raise CloudConnectError(f"device list failed: {devices.get('Err')}")
    found: list[CloudDevice] = []
    for dev in devices or []:
        if not (isinstance(dev, Mapping) and dev.get("id") and dev.get("key")):
            continue
        profile = profile_for_category(dev.get("category"))
        if profile is None:
            continue
        found.append(
            CloudDevice(
                device_id=str(dev["id"]),
                name=str(dev.get("name") or ""),
                product_name=str(dev.get("product_name") or ""),
                product_id=str(dev.get("product_id") or ""),
                mac=str(dev.get("mac") or ""),
                device_type=profile.type,
                local_key=str(dev["key"]),
            )
        )
    if not found:
        raise NoDevicesError("no supported devices listed for this cloud project")
    return sorted(found, key=lambda d: (not d.is_tested, d.device_type, d.name.lower()))
