"""NousConnection against a scripted client: pushes, watchdog, backoff, classification (no network)."""

from __future__ import annotations

import dataclasses
import threading
import time
from typing import Any

import pytest

from custom_components.nous.connection import (
    AUTH_FAILURES_BEFORE_REAUTH,
    CommandError,
    NotConnectedError,
    NousConnection,
    Timing,
    backoff_delay,
    validate_device,
)
from custom_components.nous.protocol import ErrorKind, TcpProbe

from .fakes import FULL, ClientFactory, FakeClient, wait_for

FAST = Timing(
    heartbeat_s=0.02,
    status_refresh_s=10.0,
    watchdog_s=0.15,
    backoff_initial_s=0.01,
    backoff_max_s=0.04,
    probe_timeout_s=0.01,
)


class Recorder:
    def __init__(self) -> None:
        self.dps: list[tuple[dict[str, Any], bool]] = []
        self.errors: list[tuple[ErrorKind, str]] = []
        self.auth_failed = threading.Event()
        self.probes: list[bool] = []  # was the client closed when we probed?

    def connection(self, factory: ClientFactory, probe: TcpProbe = TcpProbe.ACCEPTED, timing: Timing = FAST):
        def fake_probe(host: str, port: int, timeout: float) -> TcpProbe:
            self.probes.append(all(c.closed for c in factory.made))
            return probe

        return NousConnection(
            "192.0.2.1",
            factory,
            on_dps=lambda dps, full: self.dps.append((dps, full)),
            on_unavailable=lambda kind, msg: self.errors.append((kind, msg)),
            on_auth_failed=self.auth_failed.set,
            timing=timing,
            probe=fake_probe,
        )


@pytest.fixture
def rec():
    return Recorder()


@pytest.fixture
def running():
    """Collect connections and make sure every worker thread is stopped (the HA plugin checks)."""
    conns: list[NousConnection] = []
    yield conns.append
    for conn in conns:
        conn.stop(timeout=2)
        assert not conn.is_alive


def test_backoff_doubles_to_cap():
    t = Timing(backoff_initial_s=5, backoff_max_s=60)
    assert [backoff_delay(n, t) for n in range(0, 7)] == [0, 5, 10, 20, 40, 60, 60]


def test_full_status_then_partial_pushes(rec, running):
    """E5 + E6: first a full status, then partial pushes; DP-less frames are ignored."""
    client = FakeClient(pushes=[{"dps": {"4": 81, "5": 191}}, {"dps": {}}, {"t": 1}, {"dps": {"6": 2419}}])
    conn = rec.connection(ClientFactory(client))
    running(conn)
    conn.start()
    assert wait_for(lambda: len(rec.dps) >= 3)
    assert rec.dps[0] == (FULL["dps"], True)
    assert rec.dps[1:3] == [({"4": 81, "5": 191}, False), ({"6": 2419}, False)]
    assert rec.errors == []
    assert wait_for(lambda: client.heartbeats >= 1)
    assert client.writes == []


def test_periodic_status_resync(rec, running):
    client = FakeClient()
    conn = rec.connection(ClientFactory(client), timing=dataclasses.replace(FAST, status_refresh_s=0.03))
    running(conn)
    conn.start()
    assert wait_for(lambda: sum(1 for _, full in rec.dps if full) >= 3)


def test_watchdog_verifies_silence_with_status(rec, running):
    """E7: a quiet but live socket (nothing changes) answers status(): the session continues."""
    client = FakeClient()
    timing = dataclasses.replace(FAST, watchdog_s=0.05)
    conn = rec.connection(ClientFactory(client), timing=timing)
    running(conn)
    conn.start()
    assert wait_for(lambda: client.status_calls >= 3)
    assert rec.errors == []
    assert conn.failures == 0


def test_watchdog_reconnects_half_open_session(rec, running):
    """E7: silence, then the verifying status() fails (socket power-cycled) → close and reconnect."""
    first = FakeClient(statuses=[FULL, {"Err": "901", "Error": "Network Error: Unable to Connect"}])
    second = FakeClient(pushes=[{"dps": {"5": 0}}])
    factory = ClientFactory(first, second)
    timing = dataclasses.replace(FAST, watchdog_s=0.05)
    conn = rec.connection(factory, probe=TcpProbe.UNREACHABLE, timing=timing)
    running(conn)
    conn.start()
    assert wait_for(lambda: rec.errors and len(factory.made) >= 2)
    assert rec.errors[0][0] is ErrorKind.CANNOT_CONNECT
    assert first.closed
    assert wait_for(lambda: ({"5": 0}, False) in rec.dps)


class AckOnlyClient(FakeClient):
    """Answers every receive() with a DP-less heartbeat ack, like an idle socket."""

    def receive(self) -> Any:
        time.sleep(0.01)
        return {"dps": None} if self.status_calls % 2 else {}


def test_dpless_frames_are_not_merged(rec, running):
    """E6: frames without DPs are ignored (real TinyTuya swallows heartbeat acks before we see them)."""
    client = AckOnlyClient()
    conn = rec.connection(ClientFactory(client))
    running(conn)
    conn.start()
    time.sleep(4 * FAST.watchdog_s)
    assert rec.errors == []
    assert rec.dps == [(FULL["dps"], True)]


def test_busy_device_is_classified_and_backs_off(rec, running):
    """E1: 901 while the port accepts then resets → device_busy, retried with backoff, never stops."""
    client = FakeClient(statuses=[{"Err": "901", "Error": "Network Error: Unable to Connect"}])
    factory = ClientFactory(client)
    conn = rec.connection(factory, probe=TcpProbe.RESET)
    running(conn)
    conn.start()
    assert wait_for(lambda: len(rec.errors) >= 4)
    assert {kind for kind, _ in rec.errors} == {ErrorKind.DEVICE_BUSY}
    assert not rec.auth_failed.is_set()
    assert all(rec.probes), "the probe must run after our own socket is closed"
    assert conn.failures >= 4


def test_unreachable_device(rec, running):
    """E4: 905 and the port unreachable → cannot_connect, keeps retrying."""
    client = FakeClient(statuses=[{"Err": "905", "Error": "Network Error: Device Unreachable"}])
    conn = rec.connection(ClientFactory(client), probe=TcpProbe.UNREACHABLE)
    running(conn)
    conn.start()
    assert wait_for(lambda: len(rec.errors) >= 3)
    assert {kind for kind, _ in rec.errors} == {ErrorKind.CANNOT_CONNECT}
    assert conn.is_alive


def test_recovers_after_power_up_and_takes_relay_from_device(rec, running):
    """E4 + E5: offline, then back with the relay off; the new full status is reported as is."""
    off = {"dps": {**FULL["dps"], "1": False}}
    client = FakeClient(statuses=[{"Err": "905", "Error": "x"}, {"Err": "905", "Error": "x"}, off])
    conn = rec.connection(ClientFactory(client), probe=TcpProbe.UNREACHABLE)
    running(conn)
    conn.start()
    assert wait_for(lambda: rec.dps)
    assert rec.dps[0] == (off["dps"], True)
    assert conn.failures == 0


def test_repeated_invalid_auth_stops_and_requests_reauth(rec):
    """E2: 904 on a reachable host, several times in a row → reauth, and the thread stops (no retry loop)."""
    client = FakeClient(statuses=[{"Err": "904", "Error": "Unexpected Payload from Device"}])
    factory = ClientFactory(client)
    conn = rec.connection(factory, probe=TcpProbe.ACCEPTED)
    conn.start()
    assert rec.auth_failed.wait(2)
    conn.stop(timeout=2)
    assert not conn.is_alive
    assert len(rec.errors) == AUTH_FAILURES_BEFORE_REAUTH
    assert {kind for kind, _ in rec.errors} == {ErrorKind.INVALID_AUTH}
    assert client.status_calls == AUTH_FAILURES_BEFORE_REAUTH


def test_auth_counter_resets_on_success(rec, running):
    bad = {"Err": "914", "Error": "Check device key or version"}
    client = FakeClient(statuses=[bad, bad, FULL, bad, bad, FULL])
    # The FULL session must end for the next status to be read: make it silent → watchdog.
    conn = rec.connection(ClientFactory(client), probe=TcpProbe.ACCEPTED)
    running(conn)
    conn.start()
    assert wait_for(lambda: sum(1 for _, full in rec.dps if full) >= 2, timeout=3)
    assert not rec.auth_failed.is_set()


def test_failed_periodic_status_ends_session(rec, running):
    """E7: a failed resync status() is an error, not ignored."""
    timing = Timing(heartbeat_s=0.02, status_refresh_s=0.03, watchdog_s=5, backoff_initial_s=0.01,
                    backoff_max_s=0.02, probe_timeout_s=0.01)
    client = FakeClient(statuses=[FULL, {"Err": "901", "Error": "x"}, FULL])
    conn = rec.connection(ClientFactory(client), probe=TcpProbe.UNREACHABLE, timing=timing)
    running(conn)
    conn.start()
    assert wait_for(lambda: rec.errors and sum(1 for _, full in rec.dps if full) >= 2)
    assert rec.errors[0][0] is ErrorKind.CANNOT_CONNECT


def test_error_frame_while_receiving_ends_session(rec, running):
    client = FakeClient(pushes=[{"Err": "901", "Error": "Network Error"}])
    conn = rec.connection(ClientFactory(client), probe=TcpProbe.RESET)
    running(conn)
    conn.start()
    assert wait_for(lambda: rec.errors)
    assert rec.errors[0][0] is ErrorKind.DEVICE_BUSY


def test_undecodable_frame_during_session_is_tolerated(rec, running):
    """A 904 on receive() (seen with acks on a live session in the PoC) does not drop the session."""
    client = FakeClient(pushes=[{"Err": "904", "Error": "Unexpected Payload"}, {"dps": {"5": 5}}])
    conn = rec.connection(ClientFactory(client))
    running(conn)
    conn.start()
    assert wait_for(lambda: ({"5": 5}, False) in rec.dps)
    assert rec.errors == []


def test_socket_exception_is_cannot_connect(rec, running):
    client = FakeClient(statuses=[ConnectionResetError("reset"), FULL])
    conn = rec.connection(ClientFactory(client))
    running(conn)
    conn.start()
    assert wait_for(lambda: rec.errors and rec.dps)
    assert rec.errors[0][0] is ErrorKind.CANNOT_CONNECT


def test_stop_closes_and_joins(rec):
    client = FakeClient()
    conn = rec.connection(ClientFactory(client))
    conn.start()
    assert wait_for(lambda: rec.dps)
    conn.stop(timeout=2)
    assert not conn.is_alive
    assert client.closed
    assert client.writes == []


# -- validate_device (config flow check) -------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "probe", "expected"),
    [
        (FULL, TcpProbe.ACCEPTED, None),
        ({"Err": "904", "Error": "Unexpected Payload"}, TcpProbe.ACCEPTED, ErrorKind.INVALID_AUTH),  # E2/E3
        ({"Err": "914", "Error": "Check device key or version"}, TcpProbe.ACCEPTED, ErrorKind.INVALID_AUTH),
        ({"Err": "901", "Error": "Unable to Connect"}, TcpProbe.RESET, ErrorKind.DEVICE_BUSY),  # E1
        ({"Err": "905", "Error": "Unreachable"}, TcpProbe.UNREACHABLE, ErrorKind.CANNOT_CONNECT),  # E4
        ({"dps": {}}, TcpProbe.ACCEPTED, ErrorKind.UNKNOWN),  # no DPs, no code: not a success
        (ConnectionResetError("reset"), TcpProbe.ACCEPTED, ErrorKind.CANNOT_CONNECT),
    ],
)
def test_validate_device(status, probe, expected):
    client = FakeClient(statuses=[status])
    closed_at_probe: list[bool] = []

    def fake_probe(host, port, timeout):
        closed_at_probe.append(client.closed)
        return probe

    assert validate_device("192.0.2.1", lambda: client, probe=fake_probe) is expected
    assert client.closed
    assert all(closed_at_probe), "probe only after our socket is closed"
    assert client.writes == []


# -- commands (M5, B1) -----------------------------------------------------------------------


def test_command_refused_without_session(rec):
    """E17: no live session → refused at once, nothing queued for later."""
    conn = rec.connection(ClientFactory(FakeClient()))
    future = conn.set_dps({"1": True})
    with pytest.raises(NotConnectedError):
        future.result(0)


def test_command_sent_through_worker_and_confirmed(rec, running):
    client = FakeClient()
    conn = rec.connection(ClientFactory(client))
    running(conn)
    conn.start()
    assert wait_for(lambda: conn.connected)
    conn.set_dps({"1": False}).result(2)
    assert client.writes == [("set_value", (1, False), {"nowait": True})]
    assert wait_for(lambda: ({"1": False}, False) in rec.dps)  # the confirmation push (E18)
    assert client.timeouts[-1] == FAST.receive_timeout_s  # back to the short receive wait


def test_missing_confirmation_triggers_status_resync(rec, running):
    """E18: no confirmation push after a write → a full status() within the confirmation timeout."""
    client = FakeClient()
    client.confirm_writes = False
    timing = dataclasses.replace(FAST, watchdog_s=5, confirm_timeout_s=0.05)
    conn = rec.connection(ClientFactory(client), timing=timing)
    running(conn)
    conn.start()
    assert wait_for(lambda: conn.connected)
    calls_before = client.status_calls
    conn.set_dps({"1": True}).result(2)
    assert wait_for(lambda: client.status_calls > calls_before)
    assert sum(1 for _, full in rec.dps if full) == 2


def test_device_error_on_command_fails_it_and_reconnects(rec, running):
    client = FakeClient()
    client.set_replies.append({"Err": "901", "Error": "Network Error"})
    conn = rec.connection(ClientFactory(client), probe=TcpProbe.UNREACHABLE)
    running(conn)
    conn.start()
    assert wait_for(lambda: conn.connected)
    with pytest.raises(CommandError):
        conn.set_dps({"1": True}).result(2)
    assert wait_for(lambda: rec.errors)
    assert rec.errors[0][0] is ErrorKind.CANNOT_CONNECT


def test_expired_command_is_never_sent(rec, running):
    """E17: a command that could not go out in time fails instead of switching later."""
    client = FakeClient(recv_wait=0.05)
    timing = dataclasses.replace(FAST, command_timeout_s=-1.0)
    conn = rec.connection(ClientFactory(client), timing=timing)
    running(conn)
    conn.start()
    assert wait_for(lambda: conn.connected)
    with pytest.raises(NotConnectedError, match="expired"):
        conn.set_dps({"1": True}).result(2)
    assert client.writes == []


def test_pending_commands_fail_on_stop(rec):
    conn = rec.connection(ClientFactory(FakeClient()))
    conn.connected = True  # pretend a session is live, without a thread to send it
    future = conn.set_dps({"1": True})
    conn.stop()
    with pytest.raises(NotConnectedError):
        future.result(0)


def test_multi_dp_command_is_one_message(rec, running):
    """B1: several DPs go out together (set_multiple_values), confirmed when every one was pushed back."""
    client = FakeClient()
    timing = dataclasses.replace(FAST, watchdog_s=5, confirm_timeout_s=0.3)
    conn = rec.connection(ClientFactory(client), timing=timing)
    running(conn)
    conn.start()
    assert wait_for(lambda: conn.connected)
    calls_before = client.status_calls
    conn.set_dps({"20": True, 21: "white", "22": 500}).result(2)
    assert client.writes == [("set_multiple_values", ({"20": True, "21": "white", "22": 500},), {"nowait": True})]
    assert wait_for(lambda: ({"20": True, "21": "white", "22": 500}, False) in rec.dps)
    time.sleep(0.4)
    assert client.status_calls == calls_before  # fully confirmed: no resync


def test_partly_confirmed_command_resyncs(rec, running):
    """E33: confirmation compares values; a DP pushed back with another value (or not at all) → resync."""
    client = FakeClient()
    client.confirm_writes = False
    timing = dataclasses.replace(FAST, watchdog_s=5, confirm_timeout_s=0.1)
    conn = rec.connection(ClientFactory(client), timing=timing)
    running(conn)
    conn.start()
    assert wait_for(lambda: conn.connected)
    calls_before = client.status_calls
    conn.set_dps({"20": True, "22": 500}).result(2)
    client.pushes.append({"dps": {"20": True, "22": 490}})  # 22 came back different
    assert wait_for(lambda: client.status_calls > calls_before)


def test_queued_commands_are_coalesced(rec, running):
    """E33: commands queued together (a slider drag) go out as one message, the latest value per DP winning."""
    client = FakeClient(recv_wait=0.2)
    conn = rec.connection(ClientFactory(client), timing=dataclasses.replace(FAST, watchdog_s=5))
    running(conn)
    conn.start()
    assert wait_for(lambda: conn.connected)
    time.sleep(0.05)  # the worker is now blocked in receive()
    futures = [conn.set_dps({"22": v}) for v in (100, 200, 300)] + [conn.set_dps({"23": 0})]
    for future in futures:
        future.result(2)
    assert client.writes == [("set_multiple_values", ({"22": 300, "23": 0},), {"nowait": True})]


def test_empty_command_is_refused(rec):
    conn = rec.connection(ClientFactory(FakeClient()))
    conn.connected = True
    with pytest.raises(ValueError):
        conn.set_dps({}).result(0)


# -- device type check at setup (B2, E30) ------------------------------------------------------

BULB_STATUS = {"dps": {"20": True, "21": "white", "22": 550, "23": 0, "24": "016403e803e8", "25": "000e0d", "26": 0}}


@pytest.mark.parametrize(
    ("status", "required", "expected"),
    [
        (FULL, {"1", "4", "5", "6"}, None),  # the socket as a socket
        (BULB_STATUS, {"20", "21", "22", "23", "24"}, None),  # the bulb as a bulb
        (FULL, {"20", "21", "22", "23", "24"}, ErrorKind.UNSUPPORTED_DEVICE),  # the socket chosen as a bulb
        (BULB_STATUS, {"1", "4", "5", "6"}, ErrorKind.UNSUPPORTED_DEVICE),  # the bulb chosen as a socket
        ({"dps": {"1": True, "2": "white", "3": 255}}, {"20", "21", "22", "23", "24"}, ErrorKind.UNSUPPORTED_DEVICE),  # v1 bulb
    ],
)
def test_validate_device_checks_required_dps(status, required, expected):
    client = FakeClient(statuses=[status])
    probes: list[str] = []
    result = validate_device("192.0.2.1", lambda: client, probe=lambda *a: probes.append("probe"), required_dps=required)
    assert result is expected
    assert probes == []  # the device answered: nothing to classify
    assert client.closed and client.writes == []
