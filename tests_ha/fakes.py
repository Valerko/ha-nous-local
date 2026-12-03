"""A scripted stand-in for tinytuya.OutletDevice (no network)."""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any

FULL = {"dps": {"1": True, "2": 0, "4": 80, "5": 190, "6": 2422, "7": False}}


class FakeClient:
    """status() pops scripted replies (last one repeats); receive() pops pushes, else waits a bit and returns None."""

    def __init__(self, statuses: list[Any] | None = None, pushes: list[Any] | None = None, recv_wait: float = 0.005):
        self.statuses = deque(statuses if statuses is not None else [FULL])
        self.pushes = deque(pushes or [])
        self.recv_wait = recv_wait
        self.status_calls = 0
        self.heartbeats = 0
        self.closed = False
        self.writes: list[Any] = []  # set_value calls, plus any unexpected method (must not happen)
        self.set_replies: deque[Any] = deque()  # scripted set_value results (None = sent, nowait)
        self.confirm_writes = True
        self.timeouts: list[float] = []

    def status(self) -> Any:
        self.status_calls += 1
        reply = self.statuses.popleft() if len(self.statuses) > 1 else self.statuses[0]
        if isinstance(reply, BaseException):
            raise reply
        return reply

    def receive(self) -> Any:
        if self.pushes:
            return self.pushes.popleft()
        time.sleep(self.recv_wait)
        return None

    def heartbeat(self, nowait: bool = True) -> Any:
        self.heartbeats += 1
        return None

    def set_value(self, index: int, value: Any, nowait: bool = False) -> Any:
        """The only write. Records it; optionally the device confirms with a push, like the real one."""
        self.writes.append(("set_value", (index, value), {"nowait": nowait}))
        reply = self.set_replies.popleft() if self.set_replies else None
        if isinstance(reply, BaseException):
            raise reply
        if reply is None and self.confirm_writes:
            self.pushes.append({"dps": {str(index): value}})
        return reply

    def set_multiple_values(self, data: dict[str, Any], nowait: bool = False) -> Any:
        """The multi-DP write (one message). Confirmed with one push of all DPs, like set_value."""
        self.writes.append(("set_multiple_values", (dict(data),), {"nowait": nowait}))
        reply = self.set_replies.popleft() if self.set_replies else None
        if isinstance(reply, BaseException):
            raise reply
        if reply is None and self.confirm_writes:
            self.pushes.append({"dps": {str(k): v for k, v in data.items()}})
        return reply

    def set_socketTimeout(self, s: float) -> None:
        self.timeouts.append(s)

    def close(self) -> None:
        self.closed = True

    def __getattr__(self, name: str) -> Any:  # turn_on, set_value, ... → recorded, never expected
        def write(*args: Any, **kwargs: Any) -> None:
            self.writes.append((name, args, kwargs))

        return write


class ClientFactory:
    """Hands out scripted clients in order; the last one is reused for further reconnects."""

    def __init__(self, *clients: FakeClient):
        self.clients = list(clients)
        self.made: list[FakeClient] = []
        self.lock = threading.Lock()

    def __call__(self) -> FakeClient:
        with self.lock:
            client = self.clients.pop(0) if len(self.clients) > 1 else self.clients[0]
            self.made.append(client)
            return client


def wait_for(predicate, timeout: float = 2.0, interval: float = 0.005) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()
