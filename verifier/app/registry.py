"""In-memory registry of verification runs.

The control plane owns the durable record; this process keeps a run only
while it executes, plus a bounded tail of finished runs so a poll that
arrives just after completion still gets the result. Keeping no history at
all would make the final poll race with the thread exiting.
"""
from __future__ import annotations

import threading
from collections import OrderedDict

from app.orchestrator import RunState

# Enough that a slow poller cannot miss a result, small enough that a
# long-lived worker cannot grow without bound.
MAX_FINISHED_RUNS = 50


class RunRegistry:
    def __init__(self, max_concurrent: int = 1) -> None:
        self._lock = threading.Lock()
        self._active: dict[str, RunState] = {}
        self._finished: OrderedDict[str, RunState] = OrderedDict()
        self._threads: dict[str, threading.Thread] = {}
        self._max_concurrent = max_concurrent

    def get(self, verification_id: str) -> RunState | None:
        with self._lock:
            return self._active.get(verification_id) or self._finished.get(verification_id)

    def active_count(self) -> int:
        with self._lock:
            return len(self._active)

    def at_capacity(self) -> bool:
        with self._lock:
            return len(self._active) >= self._max_concurrent

    def register(self, state: RunState) -> bool:
        """Claim a slot. Returns False if the id is already known or busy."""
        with self._lock:
            key = state.request.verification_id
            if key in self._active or key in self._finished:
                return False
            if len(self._active) >= self._max_concurrent:
                return False
            self._active[key] = state
            return True

    def attach_thread(self, verification_id: str, thread: threading.Thread) -> None:
        with self._lock:
            self._threads[verification_id] = thread

    def retire(self, verification_id: str) -> None:
        with self._lock:
            state = self._active.pop(verification_id, None)
            self._threads.pop(verification_id, None)
            if state is not None:
                self._finished[verification_id] = state
                while len(self._finished) > MAX_FINISHED_RUNS:
                    self._finished.popitem(last=False)

    def active_ids(self) -> list[str]:
        with self._lock:
            return list(self._active)
