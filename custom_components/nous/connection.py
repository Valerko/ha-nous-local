"""The persistent TinyTuya session, owned by one worker thread. No Home Assistant imports.

The A1 socket accepts one local client at a time (E1), the P4 bulb three (E27); either way
everything that talks to the device goes through this single thread and its single socket. Results leave the thread only through the callbacks,
which the coordinator wraps with loop.call_soon_threadsafe.

Edge-case IDs (E1, E4, ...) refer to docs/ha-integration-plan.md §8.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from concurrent.futures import Future
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from .const import (
    BACKOFF_INITIAL_S,
    BACKOFF_MAX_S,
    COMMAND_TIMEOUT_S,
    CONFIRM_TIMEOUT_S,
    DEFAULT_PORT,
    HEARTBEAT_S,
    RECEIVE_TIMEOUT_S,
    SOCKET_TIMEOUT_S,
    STATUS_REFRESH_S,
    WATCHDOG_S,
)
from .protocol import (
    ERR_UNEXPECTED_PAYLOAD,
    ErrorKind,
    ProtocolError,
    TcpProbe,
    classify,
    parse_dps,
    probe_tcp,
    tuya_error_code,
)

_LOGGER = logging.getLogger(__name__)

# Consecutive auth failures on a reachable host before giving up and asking for reauth (E2).
AUTH_FAILURES_BEFORE_REAUTH = 3


class TuyaClient(Protocol):
    """The subset of tinytuya.OutletDevice the connection uses. The only writes are set_value and
    set_multiple_values, both sent by set_dps with nowait=True."""

    def status(self) -> Any: ...
    def receive(self) -> Any: ...
    def heartbeat(self, nowait: bool = True) -> Any: ...
    def set_value(self, index: int, value: Any, nowait: bool = False) -> Any: ...
    def set_multiple_values(self, data: dict[str, Any], nowait: bool = False) -> Any: ...
    def set_socketTimeout(self, s: float) -> None: ...
    def close(self) -> None: ...


class NotConnectedError(Exception):
    """A command was refused or dropped because there is no live session (E17)."""


class CommandError(Exception):
    """The device rejected a command, or the session ended while sending it."""


@dataclass(slots=True)
class _Command:
    dps: dict[str, Any]
    future: Future[None]
    deadline: float


@dataclass(frozen=True, slots=True)
class Timing:
    """Timing knobs; tests shrink them."""

    heartbeat_s: float = HEARTBEAT_S
    status_refresh_s: float = STATUS_REFRESH_S
    watchdog_s: float = WATCHDOG_S
    backoff_initial_s: float = BACKOFF_INITIAL_S
    backoff_max_s: float = BACKOFF_MAX_S
    probe_timeout_s: float = 3.0
    socket_timeout_s: float = SOCKET_TIMEOUT_S
    receive_timeout_s: float = RECEIVE_TIMEOUT_S
    command_timeout_s: float = COMMAND_TIMEOUT_S
    confirm_timeout_s: float = CONFIRM_TIMEOUT_S


def backoff_delay(failures: int, timing: Timing) -> float:
    """5, 10, 20, 40, 60, 60, ... seconds for failures = 1, 2, 3, ... (E1, E4)."""
    if failures <= 0:
        return 0.0
    return min(timing.backoff_initial_s * 2 ** (failures - 1), timing.backoff_max_s)


def make_tinytuya_client(
    host: str, device_id: str, local_key: str, version: str, *, persist: bool = True
) -> TuyaClient:
    """Real client: bounded timeouts, a single retry (we do our own backoff)."""
    import tinytuya  # noqa: PLC0415  (imported in the worker thread, not at HA import time)

    client = tinytuya.OutletDevice(
        dev_id=device_id,
        address=host,
        local_key=local_key,
        version=float(version),
        persist=persist,
        connection_timeout=SOCKET_TIMEOUT_S,
        connection_retry_limit=1,
        connection_retry_delay=1,
    )
    client.set_socketTimeout(SOCKET_TIMEOUT_S)
    client.set_socketRetryLimit(1)
    client.set_socketRetryDelay(1)
    return client


class _SessionError(Exception):
    """Ends a session. Carries either a TinyTuya error code (classified after the socket is
    closed, so the probe does not see our own connection as "busy") or an explicit kind."""

    def __init__(self, message: str, *, code: str | None = None, kind: ErrorKind | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.kind = kind


class NousConnection:
    """Runs the session loop in a daemon thread.

    Callbacks (called from the worker thread):
      on_dps(dps, full)            full=True: a complete status() reply (replace state, E5);
                                   full=False: a partial push (merge, E6).
      on_unavailable(kind, msg)    the session ended or could not start (entities go unavailable).
      on_auth_failed()             repeated invalid_auth on a reachable host: the thread stops (E2).
    """

    def __init__(
        self,
        host: str,
        client_factory: Callable[[], TuyaClient],
        *,
        on_dps: Callable[[dict[str, Any], bool], None],
        on_unavailable: Callable[[ErrorKind, str], None],
        on_auth_failed: Callable[[], None],
        port: int = DEFAULT_PORT,
        timing: Timing = Timing(),
        probe: Callable[[str, int, float], TcpProbe] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._host = host
        self._port = port
        self._factory = client_factory
        self._on_dps = on_dps
        self._on_unavailable = on_unavailable
        self._on_auth_failed = on_auth_failed
        self._timing = timing
        self._probe = probe if probe is not None else probe_tcp
        self._clock = clock
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._client: TuyaClient | None = None
        self._commands: queue.SimpleQueue[_Command] = queue.SimpleQueue()
        self.connected = False  # a session is live (set after its first full status)
        self.failures = 0
        self.auth_failures = 0

    # -- commands (any thread) -------------------------------------------------------------

    def set_dps(self, dps: Mapping[str, Any]) -> Future[None]:
        """Queue a write of one or more DPs for the worker thread, sent as one message.

        The future resolves once the command was sent. The new state itself arrives as the
        device's confirmation push (E18). Refused at once when there is no live session (E17).
        Commands queued together are coalesced: the latest value per DP wins (E33).
        """
        future: Future[None] = Future()
        if not dps:
            future.set_exception(ValueError("no data points to write"))
        elif not self.connected or self._stop.is_set():
            future.set_exception(NotConnectedError("the device is not connected"))
        else:
            command = _Command({str(dp): value for dp, value in dps.items()}, future, self._clock() + self._timing.command_timeout_s)
            self._commands.put(command)
        return future

    def _fail_pending(self, reason: str) -> None:
        while True:
            try:
                command = self._commands.get_nowait()
            except queue.Empty:
                return
            if not command.future.done():
                command.future.set_exception(NotConnectedError(reason))

    # -- lifecycle -------------------------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("already started")
        self._thread = threading.Thread(target=self._run, name=f"nous {self._host}", daemon=True)
        self._thread.start()

    def stop(self, timeout: float | None = None) -> None:
        """Blocking: signal the loop, close the socket and join the thread."""
        self._stop.set()
        self.connected = False
        self._fail_pending("the integration is stopping")
        client = self._client
        if client is not None:
            _safe_close(client)
        if self._thread is not None:
            self._thread.join(timeout)

    @property
    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # -- worker ----------------------------------------------------------------------------

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._session()
            except _SessionError as exc:
                if self._stop.is_set():
                    break
                kind = exc.kind or self._classify(exc.code)
                self._failed(kind, str(exc))
            except OSError as exc:  # TinyTuya normally returns error dicts, but sockets can raise
                if self._stop.is_set():
                    break
                self._failed(ErrorKind.CANNOT_CONNECT, repr(exc))
            except Exception as exc:  # noqa: BLE001  (a bug must not kill the thread silently)
                if self._stop.is_set():
                    break
                _LOGGER.exception("Unexpected error in the NOUS session with %s", self._host)
                self._failed(ErrorKind.UNKNOWN, repr(exc))
            if self.auth_failures >= AUTH_FAILURES_BEFORE_REAUTH:
                self._on_auth_failed()
                return
            self._fail_pending("the socket disconnected")  # never send stale commands later (E17)
            self._stop.wait(backoff_delay(self.failures, self._timing))
        self._fail_pending("the integration is stopping")

    def _failed(self, kind: ErrorKind, message: str) -> None:
        self.failures += 1
        self.auth_failures = self.auth_failures + 1 if kind is ErrorKind.INVALID_AUTH else 0
        _LOGGER.debug("NOUS session with %s ended (%s): %s; failure #%d", self._host, kind, message, self.failures)
        self._on_unavailable(kind, message)

    def _session(self) -> None:
        client = self._client = self._factory()
        try:
            self._full_status(client)  # E5: the relay state always comes from the device
            self.failures = 0
            self.auth_failures = 0
            self.connected = True
            now = self._clock()
            last_frame = last_heartbeat = last_status = now
            confirm_by: float | None = None  # waiting for the confirmation pushes (E18)
            unconfirmed: dict[str, Any] = {}  # written DP → value, until pushed back (E33)
            client.set_socketTimeout(self._timing.receive_timeout_s)
            while not self._stop.is_set():
                written = self._send_commands(client)
                if written:
                    unconfirmed.update(written)
                    confirm_by = self._clock() + self._timing.confirm_timeout_s
                msg = client.receive()  # blocks up to the receive timeout; None on timeout
                now = self._clock()
                if msg is not None:
                    code = tuya_error_code(msg)
                    if code == ERR_UNEXPECTED_PAYLOAD:
                        pass  # undecodable frame on a live session (seen with heartbeat acks): not fatal
                    elif code is not None:
                        raise _SessionError(f"receive failed: {code}", code=code)
                    else:
                        last_frame = now  # a pushed frame proves the link (E7)
                        dps = parse_dps(msg, require_nonempty=False)
                        if dps:
                            for dp, value in dps.items():
                                if dp in unconfirmed and unconfirmed[dp] == value:
                                    del unconfirmed[dp]
                            if not unconfirmed:
                                confirm_by = None
                            self._on_dps(dps, False)
                if now - last_frame > self._timing.watchdog_s:
                    # E7: silence is normal when nothing changes (TinyTuya swallows the empty heartbeat
                    # acks, so they never show up here). Ask: a live socket answers status(), a
                    # half-open one fails and ends the session.
                    last_status = 0.0
                if confirm_by is not None and now >= confirm_by:
                    last_status = 0.0  # not (fully) confirmed: resync with a full status now (E18)
                if now - last_status >= self._timing.status_refresh_s:
                    self._full_status(client)  # E6 resync; a failure ends the session (E7)
                    last_status = last_frame = now
                    confirm_by = None  # the full status is the truth now
                    unconfirmed.clear()
                if now - last_heartbeat >= self._timing.heartbeat_s:
                    client.heartbeat(nowait=True)
                    last_heartbeat = now
        finally:
            self.connected = False
            self._client = None
            _safe_close(client)

    def _send_commands(self, client: TuyaClient) -> dict[str, Any]:
        """Send everything queued as ONE message, the latest value per DP winning (E33).

        Returns the DPs written ({} if nothing went out).
        """
        batch: list[_Command] = []
        while True:
            try:
                command = self._commands.get_nowait()
            except queue.Empty:
                break
            if command.future.done():  # cancelled by the caller
                continue
            if self._clock() > command.deadline:
                command.future.set_exception(NotConnectedError("the command expired before it could be sent"))
                continue
            batch.append(command)
        if not batch:
            return {}
        dps: dict[str, Any] = {}
        for command in batch:
            dps.update(command.dps)
        client.set_socketTimeout(self._timing.socket_timeout_s)
        try:
            if len(dps) == 1:
                ((dp, value),) = dps.items()
                response = client.set_value(int(dp), value, nowait=True)
            else:
                response = client.set_multiple_values(dict(dps), nowait=True)
        except OSError as exc:
            _fail_all(batch, CommandError(f"sending failed: {exc!r}"))
            raise
        finally:
            client.set_socketTimeout(self._timing.receive_timeout_s)
        code = tuya_error_code(response)
        if code is not None:
            _fail_all(batch, CommandError(f"device error {code}"))
            raise _SessionError(f"command failed: {code}", code=code)
        for command in batch:
            command.future.set_result(None)
        return dps

    def _full_status(self, client: TuyaClient) -> None:
        client.set_socketTimeout(self._timing.socket_timeout_s)
        try:
            response = client.status()
        finally:
            client.set_socketTimeout(self._timing.receive_timeout_s)
        try:
            dps = parse_dps(response)
        except ProtocolError as exc:
            raise _SessionError(str(exc), code=exc.code) from exc
        self._on_dps(dps, True)

    def _classify(self, code: str | None) -> ErrorKind:
        """Called with our socket already closed. A reply without DPs and without a code is UNKNOWN."""
        if code is None:
            return ErrorKind.UNKNOWN
        # The probe distinguishes a busy slot (E1) and an unreachable host (E4) from bad credentials (E2).
        return classify(code, self._probe(self._host, self._port, self._timing.probe_timeout_s))


def _fail_all(commands: list[_Command], exc: Exception) -> None:
    for command in commands:
        if not command.future.done():
            command.future.set_exception(exc)


def _safe_close(client: TuyaClient) -> None:
    try:
        client.close()
    except Exception:  # noqa: BLE001
        _LOGGER.debug("Error while closing the TinyTuya client", exc_info=True)


def validate_device(
    host: str,
    client_factory: Callable[[], TuyaClient],
    *,
    port: int = DEFAULT_PORT,
    probe: Callable[[str, int, float], TcpProbe] | None = None,
    probe_timeout_s: float = 3.0,
    required_dps: Iterable[str] = (),
) -> ErrorKind | None:
    """Blocking, for the config flow: one status read. None if it returned real DPs including
    every one in required_dps (the device type's, E30), else why not.

    The socket is closed before the probe, so our own connection is not mistaken for "busy" (E1).
    """
    code: str | None = None
    try:
        client = client_factory()
        try:
            dps = parse_dps(client.status())
            missing = {str(dp) for dp in required_dps} - set(dps)
            if missing:
                _LOGGER.debug("Device at %s lacks the DPs %s (has %s)", host, sorted(missing), sorted(dps))
                return ErrorKind.UNSUPPORTED_DEVICE
            return None
        except ProtocolError as exc:
            code = exc.code
        finally:
            _safe_close(client)
    except OSError:
        return ErrorKind.CANNOT_CONNECT
    if code is None:
        return ErrorKind.UNKNOWN
    return classify(code, (probe if probe is not None else probe_tcp)(host, port, probe_timeout_s))
