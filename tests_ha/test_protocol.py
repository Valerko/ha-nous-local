"""Unit tests for custom_components.nous.protocol (pure, no device, no HA instance)."""

import json
import socket
import struct
import threading
from pathlib import Path

import pytest

from custom_components.nous import const
from custom_components.nous.protocol import (
    DeviceState,
    EnergyIntegrator,
    ErrorKind,
    ProtocolError,
    TcpProbe,
    classify,
    merge_dps,
    parse_dps,
    probe_tcp,
    redact,
    tuya_error_code,
)

ROOT = Path(__file__).resolve().parent.parent

# --- parse_dps --------------------------------------------------------------------------


def test_parse_full_status():
    assert parse_dps({"devId": "x", "dps": {"1": True, "6": 2438}}) == {"1": True, "6": 2438}


def test_parse_normalises_int_keys():
    assert parse_dps({"dps": {1: False}}) == {"1": False}


@pytest.mark.parametrize("resp", [None, "x", 3, ["dps"]])
def test_parse_rejects_non_mapping(resp):
    with pytest.raises(ProtocolError):
        parse_dps(resp)


def test_parse_status_requires_dps():
    with pytest.raises(ProtocolError, match="no 'dps'"):
        parse_dps({"t": 1})
    with pytest.raises(ProtocolError, match="empty"):
        parse_dps({"dps": {}})


@pytest.mark.parametrize("code", ["901", "904", "905", "914"])
def test_parse_surfaces_tinytuya_error_code(code):
    with pytest.raises(ProtocolError) as exc:
        parse_dps({"Err": code, "Error": "boom", "Payload": None})
    assert exc.value.code == code


def test_parse_push_allows_partial_and_empty_frames():  # E6
    assert parse_dps({"dps": {"4": 70, "5": 173}}, require_nonempty=False) == {"4": 70, "5": 173}
    assert parse_dps(None, require_nonempty=False) == {}
    assert parse_dps({"t": 1}, require_nonempty=False) == {}  # heartbeat ack


def test_tuya_error_code():
    assert tuya_error_code({"Err": "901"}) == "901"
    assert tuya_error_code({"dps": {}}) is None
    assert tuya_error_code(None) is None


def test_merge_partial_push_onto_full_state():  # E6
    full = {"1": True, "4": 81, "5": 199, "6": 2438, "7": False}
    assert merge_dps(full, {"5": 205}) == {**full, "5": 205}
    assert full["5"] == 199  # input not mutated


# --- classify ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "probe", "kind"),
    [
        ("904", TcpProbe.ACCEPTED, ErrorKind.INVALID_AUTH),  # E2: rotated key
        ("914", None, ErrorKind.INVALID_AUTH),  # E3: 3.4/3.5 with this device
        ("904", TcpProbe.UNREACHABLE, ErrorKind.CANNOT_CONNECT),
        ("901", TcpProbe.RESET, ErrorKind.DEVICE_BUSY),  # E1: another client holds the slot
        ("905", TcpProbe.RESET, ErrorKind.DEVICE_BUSY),
        ("904", TcpProbe.RESET, ErrorKind.DEVICE_BUSY),  # E28: the bulb's 4th client gets 904, the probe shows "full"
        ("914", TcpProbe.RESET, ErrorKind.DEVICE_BUSY),
        ("902", TcpProbe.ACCEPTED, ErrorKind.INVALID_AUTH),  # E3: 3.2 timed out on a free device
        ("902", TcpProbe.UNREACHABLE, ErrorKind.CANNOT_CONNECT),
        ("905", TcpProbe.UNREACHABLE, ErrorKind.CANNOT_CONNECT),  # E4: device off
        ("901", TcpProbe.REFUSED, ErrorKind.CANNOT_CONNECT),
        ("901", None, ErrorKind.CANNOT_CONNECT),
        (None, None, ErrorKind.UNKNOWN),
        ("999", TcpProbe.ACCEPTED, ErrorKind.UNKNOWN),
    ],
)
def test_classify(code, probe, kind):
    assert classify(code, probe) is kind


# --- probe_tcp against real local sockets ------------------------------------------------


class _Server:
    """One-shot localhost TCP server. behaviour: 'hold' (accept and keep open), 'reset' (accept, then RST,
    like the A1 when busy) or 'close' (accept, then a normal close, like the P4 when its 3 sessions are taken)."""

    def __init__(self, behaviour: str) -> None:
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        self.done = threading.Event()
        self.thread = threading.Thread(target=self._run, args=(behaviour,), daemon=True)
        self.thread.start()

    def _run(self, behaviour: str) -> None:
        conn, _ = self.srv.accept()
        if behaviour == "reset":
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            conn.close()  # RST, like the device when its single slot is taken
        elif behaviour == "close":
            conn.close()  # FIN: the probe reads EOF (E28)
        else:
            self.done.wait(3)
            conn.close()
        self.srv.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.done.set()
        self.thread.join(5)  # the HA test plugin fails tests that leave threads behind


@pytest.mark.usefixtures("socket_enabled")
def test_probe_accepted():
    with _Server("hold") as srv:
        assert probe_tcp("127.0.0.1", srv.port, timeout=0.5) is TcpProbe.ACCEPTED


@pytest.mark.usefixtures("socket_enabled")
def test_probe_reset():  # E1
    with _Server("reset") as srv:
        assert probe_tcp("127.0.0.1", srv.port, timeout=1) is TcpProbe.RESET


@pytest.mark.usefixtures("socket_enabled")
def test_probe_closed_is_busy():  # E28: the P4 bulb closes (EOF) when all 3 sessions are taken
    with _Server("close") as srv:
        assert probe_tcp("127.0.0.1", srv.port, timeout=1) is TcpProbe.RESET


@pytest.mark.usefixtures("socket_enabled")
def test_probe_refused():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()  # nothing listening
    assert probe_tcp("127.0.0.1", port, timeout=1) is TcpProbe.REFUSED


@pytest.mark.usefixtures("socket_enabled")
def test_probe_unreachable(monkeypatch):
    def boom(self, addr):
        raise OSError(64, "Host is down")

    monkeypatch.setattr(socket.socket, "connect", boom)
    assert probe_tcp("192.0.2.1", 6668, timeout=0.1) is TcpProbe.UNREACHABLE


@pytest.mark.usefixtures("socket_enabled")
def test_probe_reset_during_connect(monkeypatch):
    """E1: the device's RST can arrive before connect() returns (seen on macOS): still busy, not unreachable."""

    def reset(self, addr):
        raise ConnectionResetError(54, "Connection reset by peer")

    monkeypatch.setattr(socket.socket, "connect", reset)
    assert probe_tcp("192.0.2.1", 6668, timeout=0.1) is TcpProbe.RESET


# --- DeviceState scaling (E13) -------------------------------------------------------------


def test_device_state_scaling_matches_verified_readings():
    # Exp. C2 / Tuya app: 81 mA, 19.9 W, 243.8 V
    state = DeviceState.from_dps({"1": True, "2": 0, "4": 81, "5": 199, "6": 2438, "7": False})
    assert state == DeviceState(relay=True, power_w=19.9, voltage_v=243.8, current_ma=81, over_current=False)


def test_device_state_missing_and_bad_types_are_none():
    state = DeviceState.from_dps({"1": 1, "5": "x", "6": True})
    assert state == DeviceState()


# --- EnergyIntegrator (E11) ------------------------------------------------------------------


def test_energy_constant_power():
    e = EnergyIntegrator()
    for t in range(0, 3601, 60):  # samples every minute, within max_gap
        e.add(t, 1000)
    assert e.total_kwh == pytest.approx(1.0)


def test_energy_trapezoid():
    e = EnergyIntegrator()
    e.add(0, 0)
    e.add(60, 120)  # mean 60 W over 60 s = 1 Wh
    assert e.total_kwh == pytest.approx(0.001)


def test_energy_gap_not_integrated():
    e = EnergyIntegrator(max_gap_s=120)
    e.add(0, 800)
    e.add(1000, 800)  # 1000 s gap: re-baseline only
    assert e.total_kwh == 0
    e.add(1060, 800)
    assert e.total_kwh == pytest.approx(800 * 60 / 3_600_000)


def test_energy_break_baseline_on_unavailable():
    e = EnergyIntegrator()
    e.add(0, 500)
    e.break_baseline()
    e.add(10, 500)
    assert e.total_kwh == 0


def test_energy_monotonic_and_ignores_bad_samples():
    e = EnergyIntegrator(total_kwh=2.35)
    e.add(10, 100)
    e.add(5, 100)  # out of order
    e.add(10, 100)  # duplicate
    e.add(20, -50)  # negative treated as 0
    assert e.total_kwh >= 2.35
    assert e.total_kwh == pytest.approx(2.35 + (100 + 0) / 2 * 10 / 3_600_000)


def test_energy_rejects_negative_restore():
    with pytest.raises(ValueError):
        EnergyIntegrator(total_kwh=-1)


def test_energy_kettle_run_magnitude():
    # ~818 W for 8.6 min ≈ 117 Wh, the same order as the Exp. D3 integral (~118 Wh).
    e = EnergyIntegrator()
    for t in range(0, 520, 5):
        e.add(t, 818)
    assert e.total_kwh == pytest.approx(0.117, rel=0.02)


# --- misc --------------------------------------------------------------------------------


def test_redact():
    assert redact("key abc123 id dev9", ["abc123", "dev9", ""]) == "key **REDACTED** id **REDACTED**"


def test_manifest_consistent_with_repo():
    manifest = json.loads((ROOT / "custom_components/nous/manifest.json").read_text())
    assert manifest["domain"] == const.DOMAIN
    assert manifest["iot_class"] == "local_push"
    pinned = (ROOT / "requirements.txt").read_text().split()
    assert manifest["requirements"] == [p for p in pinned if p.startswith("tinytuya==")]


# --- E25: stale metering after relay OFF ---------------------------------------------------


def test_gate_by_relay_zeroes_power_and_current_when_off():
    from custom_components.nous.protocol import gate_by_relay

    off = DeviceState(relay=False, power_w=4.5, voltage_v=243.8, current_ma=18, over_current=False)
    assert gate_by_relay(off) == DeviceState(relay=False, power_w=0.0, voltage_v=243.8, current_ma=0.0, over_current=False)


@pytest.mark.parametrize("relay", [True, None])
def test_gate_by_relay_keeps_values_when_on_or_unknown(relay):
    from custom_components.nous.protocol import gate_by_relay

    state = DeviceState(relay=relay, power_w=4.5, voltage_v=243.8, current_ma=18)
    assert gate_by_relay(state) is state


def test_gate_by_relay_keeps_missing_values_missing():
    from custom_components.nous.protocol import gate_by_relay

    assert gate_by_relay(DeviceState(relay=False)) == DeviceState(relay=False)
