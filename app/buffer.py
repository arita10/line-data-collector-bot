"""Thread-safe in-memory TTL buffer for matching rework texts with follow-up images."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from app.parser import ReworkRecord


@dataclass
class BufferedReworkEntry:
    """Cached state linking a recent rework message to its Google Sheet row."""

    group_id: str
    user_id: str
    row_index: int
    record: ReworkRecord
    expires_at: float
    image_urls: List[str] = field(default_factory=list)


class ReworkBuffer:
    """In-memory TTL cache keyed by (group_id, user_id).

    Allows follow-up LINE images sent within `ttl_seconds` (default 120s)
    to be linked automatically to the Google Sheets row created by the
    same user in the same group/chat.
    """

    def __init__(
        self,
        ttl_seconds: int = 120,
        max_size: int = 1000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        if max_size <= 0:
            raise ValueError("max_size must be positive")

        self._ttl_seconds = ttl_seconds
        self._max_size = max_size
        self._clock = clock
        self._lock = threading.RLock()
        self._store: Dict[str, BufferedReworkEntry] = {}

    @staticmethod
    def make_key(group_id: Optional[str], user_id: str) -> str:
        """Build composite cache key from group_id + user_id."""
        normalized_group = (group_id or "direct").strip() or "direct"
        normalized_user = user_id.strip()
        return f"{normalized_group}:{normalized_user}"

    def _evict_expired_locked(self, now: float) -> int:
        """Remove all expired entries. Caller must hold self._lock."""
        expired_keys = [
            key for key, entry in self._store.items() if entry.expires_at <= now
        ]
        for key in expired_keys:
            del self._store[key]
        return len(expired_keys)

    def put(
        self,
        *,
        group_id: Optional[str],
        user_id: str,
        row_index: int,
        record: ReworkRecord,
    ) -> BufferedReworkEntry:
        """Store or overwrite the active rework entry for (group_id, user_id)."""
        key = self.make_key(group_id, user_id)
        now = self._clock()

        with self._lock:
            self._evict_expired_locked(now)

            # Evict the soonest-expiring entry if cache reaches capacity
            if key not in self._store and len(self._store) >= self._max_size:
                oldest_key = min(
                    self._store,
                    key=lambda k: self._store[k].expires_at,
                )
                del self._store[oldest_key]

            entry = BufferedReworkEntry(
                group_id=group_id or "direct",
                user_id=user_id,
                row_index=row_index,
                record=record,
                expires_at=now + self._ttl_seconds,
            )
            self._store[key] = entry
            return entry

    def get(
        self,
        group_id: Optional[str],
        user_id: str,
    ) -> Optional[BufferedReworkEntry]:
        """Return active entry if present and not expired; otherwise None."""
        key = self.make_key(group_id, user_id)
        now = self._clock()

        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return None
            if entry.expires_at <= now:
                del self._store[key]
                return None
            return entry

    def attach_image(
        self,
        *,
        group_id: Optional[str],
        user_id: str,
        image_url: str,
        refresh_ttl: bool = True,
    ) -> Optional[BufferedReworkEntry]:
        """Attach an uploaded image URL to an active entry.

        Optionally refreshes TTL so multi-photo bursts stay attached to the same row.
        Returns the updated entry, or None if no active entry exists.
        """
        key = self.make_key(group_id, user_id)
        now = self._clock()

        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return None
            if entry.expires_at <= now:
                del self._store[key]
                return None

            entry.image_urls.append(image_url)
            if refresh_ttl:
                entry.expires_at = now + self._ttl_seconds
            return entry

    def remove(self, group_id: Optional[str], user_id: str) -> bool:
        """Manually remove an entry from the buffer."""
        key = self.make_key(group_id, user_id)
        with self._lock:
            return self._store.pop(key, None) is not None

    def cleanup_expired(self) -> int:
        """Purge all expired entries and return the count removed."""
        with self._lock:
            return self._evict_expired_locked(self._clock())

    def active_count(self) -> int:
        """Return count of currently active (unexpired) entries."""
        with self._lock:
            self._evict_expired_locked(self._clock())
            return len(self._store)
