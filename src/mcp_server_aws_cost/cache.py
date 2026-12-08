"""A small thread-safe in-memory TTL cache.

Cost Explorer charges per API request, so identical queries made within the TTL
are answered from memory instead of calling AWS again.
"""

from __future__ import annotations

import json
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any


class TTLCache:
    """Least-recently-inserted cache whose entries expire after ``ttl_seconds``.

    A ``ttl_seconds`` of 0 disables caching entirely.
    """

    def __init__(
        self,
        ttl_seconds: int,
        max_entries: int = 256,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self._clock = clock
        self._data: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    @property
    def enabled(self) -> bool:
        return self.ttl_seconds > 0

    @staticmethod
    def make_key(namespace: str, params: dict[str, Any]) -> str:
        return namespace + ":" + json.dumps(params, sort_keys=True, default=str)

    def get(self, key: str) -> tuple[bool, Any]:
        """Return ``(found, value)``."""
        if not self.enabled:
            return False, None
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                self.misses += 1
                return False, None
            expires_at, value = entry
            if self._clock() >= expires_at:
                del self._data[key]
                self.misses += 1
                return False, None
            self.hits += 1
            return True, value

    def set(self, key: str, value: Any) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._data[key] = (self._clock() + self.ttl_seconds, value)
            self._data.move_to_end(key)
            while len(self._data) > self.max_entries:
                self._data.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)
