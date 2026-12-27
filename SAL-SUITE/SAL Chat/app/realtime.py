"""Real-time WebSocket Hub & Event Bus for SAL Chat (Thread-safe Push, Chat, Status & WebRTC Calls)."""
from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Any, Deque, Dict, Iterable, List, Optional, Set

from fastapi import WebSocket


class RealtimeHub:
    def __init__(self) -> None:
        self._sockets: Dict[int, Set[WebSocket]] = {}
        self._owner_sockets: Dict[int, Set[WebSocket]] = {}
        self._seq: int = 0
        self._events: Deque[Dict[str, Any]] = deque(maxlen=1000)
        self._lock = asyncio.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def set_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    @property
    def current_seq(self) -> int:
        return self._seq

    def is_online(self, account_id: int) -> bool:
        return bool(self._sockets.get(int(account_id)))

    def online_ids(self) -> List[int]:
        return [aid for aid, socks in self._sockets.items() if socks]

    async def connect(self, ws: WebSocket, account_id: int, owner_id: int) -> None:
        self._loop = asyncio.get_running_loop()
        await ws.accept()
        aid = int(account_id)
        oid = int(owner_id)
        async with self._lock:
            self._sockets.setdefault(aid, set()).add(ws)
            self._owner_sockets.setdefault(oid, set()).add(ws)

    async def disconnect(self, ws: WebSocket, account_id: int, owner_id: int) -> None:
        aid = int(account_id)
        oid = int(owner_id)
        async with self._lock:
            if aid in self._sockets:
                self._sockets[aid].discard(ws)
                if not self._sockets[aid]:
                    del self._sockets[aid]
            if oid in self._owner_sockets:
                self._owner_sockets[oid].discard(ws)
                if not self._owner_sockets[oid]:
                    del self._owner_sockets[oid]

    async def rebind_identity(self, ws: WebSocket, old_account_id: int, new_account_id: int) -> None:
        old_id = int(old_account_id)
        new_id = int(new_account_id)
        async with self._lock:
            if old_id in self._sockets:
                self._sockets[old_id].discard(ws)
                if not self._sockets[old_id]:
                    del self._sockets[old_id]
            self._sockets.setdefault(new_id, set()).add(ws)

    def push_sync(self, targets: Iterable[int], event_type: str, payload: Dict[str, Any]) -> int:
        """Record event & push to WebSockets safely from ANY sync FastAPI worker thread."""
        target_set = {int(t) for t in targets if t is not None}
        self._seq += 1
        seq = self._seq
        envelope = {
            "seq": seq,
            "type": event_type,
            "ts": int(time.time() * 1000),
            **payload,
        }
        self._events.append({"seq": seq, "targets": target_set, "envelope": envelope})
        try:
            running = asyncio.get_running_loop()
            running.create_task(self._deliver_ws(target_set, envelope))
        except RuntimeError:
            if self._loop is not None and self._loop.is_running():
                asyncio.run_coroutine_threadsafe(self._deliver_ws(target_set, envelope), self._loop)
        return seq

    async def push(self, targets: Iterable[int], event_type: str, payload: Dict[str, Any]) -> int:
        target_set = {int(t) for t in targets if t is not None}
        self._seq += 1
        seq = self._seq
        envelope = {
            "seq": seq,
            "type": event_type,
            "ts": int(time.time() * 1000),
            **payload,
        }
        self._events.append({"seq": seq, "targets": target_set, "envelope": envelope})
        await self._deliver_ws(target_set, envelope)
        return seq

    async def _deliver_ws(self, target_set: Set[int], envelope: Dict[str, Any]) -> None:
        sockets: Set[WebSocket] = set()
        if not target_set:
            for bucket in self._sockets.values():
                sockets.update(bucket)
        else:
            for tid in target_set:
                sockets.update(self._sockets.get(tid, set()))
                sockets.update(self._owner_sockets.get(tid, set()))
        if not sockets:
            return
        stale: List[WebSocket] = []
        for ws in list(sockets):
            try:
                await ws.send_json(envelope)
            except Exception:
                stale.append(ws)
        if stale:
            async with self._lock:
                for ws in stale:
                    for bucket in list(self._sockets.values()):
                        bucket.discard(ws)
                    for bucket in list(self._owner_sockets.values()):
                        bucket.discard(ws)

    def poll_since(self, since_seq: int, account_ids: Iterable[int]) -> List[Dict[str, Any]]:
        wanted = {int(a) for a in account_ids if a is not None}
        out: List[Dict[str, Any]] = []
        for item in self._events:
            if item["seq"] > since_seq and (not item["targets"] or (item["targets"] & wanted)):
                out.append(item["envelope"])
        return out


hub = RealtimeHub()
