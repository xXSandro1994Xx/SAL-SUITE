"""Leichtgewichtiger, Thread-sicherer In-Memory-TTL-Cache für SAL Videos."""
import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple


class TTLCache:
    """Einfacher In-Memory-Cache mit Ablaufzeit (TTL) und Maximalgröße."""

    def __init__(self, max_entries: int = 512):
        self._lock = threading.Lock()
        self._store: Dict[str, Tuple[float, Any]] = {}
        self._max_entries = max(32, int(max_entries))

    def get(self, key: str) -> Any:
        now = time.monotonic()
        with self._lock:
            entry = self._store.get(key)
            if not entry:
                return None
            expires_at, value = entry
            if expires_at <= now:
                self._store.pop(key, None)
                return None
            return value

    def set(self, key: str, value: Any, ttl_seconds: float) -> Any:
        now = time.monotonic()
        with self._lock:
            if len(self._store) >= self._max_entries:
                expired = [k for k, (exp, _) in self._store.items() if exp <= now]
                for k in expired:
                    self._store.pop(k, None)
                if len(self._store) >= self._max_entries:
                    oldest_key = min(self._store.items(), key=lambda item: item[1][0])[0]
                    self._store.pop(oldest_key, None)
            self._store[key] = (now + max(0.5, float(ttl_seconds)), value)
        return value

    def get_or_set(self, key: str, ttl_seconds: float, loader: Callable[[], Any]) -> Any:
        cached = self.get(key)
        if cached is not None:
            return cached
        value = loader()
        return self.set(key, value, ttl_seconds)

    def delete(self, key: str) -> None:
        with self._lock:
            self._store.pop(key, None)

    def delete_prefix(self, prefix: str) -> None:
        with self._lock:
            keys = [k for k in self._store if k.startswith(prefix)]
            for k in keys:
                self._store.pop(k, None)

    def clear(self) -> None:
        with self._lock:
            self._store.clear()

    def stats(self) -> Dict[str, int]:
        now = time.monotonic()
        with self._lock:
            active = sum(1 for exp, _ in self._store.values() if exp > now)
            return {"active_entries": active, "max_entries": self._max_entries}


# Gemeinsame Cache-Instanzen für Feed, Live-Status, Einstellungen & öffentliche Medien-Metadaten
feed_cache = TTLCache(max_entries=128)
live_status_cache = TTLCache(max_entries=16)
media_meta_cache = TTLCache(max_entries=1024)
settings_cache = TTLCache(max_entries=32)


def invalidate_feed_cache() -> None:
    """Leert den Startseiten-/Feed-Cache sofort nach Video- oder Kanaländerungen."""
    feed_cache.clear()


def invalidate_media_meta(video_id: Optional[str] = None, channel_id: Optional[int] = None) -> None:
    if video_id:
        media_meta_cache.delete(f"thumb:{video_id}")
    if channel_id is not None:
        media_meta_cache.delete(f"avatar:{channel_id}")
        media_meta_cache.delete(f"banner:{channel_id}")
    if not video_id and channel_id is None:
        media_meta_cache.clear()


def invalidate_settings_cache() -> None:
    settings_cache.clear()


def invalidate_all_caches() -> None:
    feed_cache.clear()
    live_status_cache.clear()
    media_meta_cache.clear()
    settings_cache.clear()
