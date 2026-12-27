"""Incoming telephone queue using Asterisk AudioSocket and the browser studio mixer."""
import asyncio
import contextlib
import hmac
import ipaddress
import math
import os
import re
import socket
import struct
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit
import wave

from fastapi import HTTPException, Request, WebSocket, WebSocketDisconnect

from modules.sip_settings import gateway_enabled, hold_music_path, phone_line_limit, sip_enabled

SAMPLES = 160
PCM_BYTES = SAMPLES * 2
MAX_WAIT_SECONDS = 3600


def read_hold_music(path: Path):
    if path.is_file():
        try:
            with wave.open(str(path), "rb") as audio:
                if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) == (1, 2, 8000):
                    data = audio.readframes(min(audio.getnframes(), 4800000))
                    if data:
                        return data + bytes(-len(data) % PCM_BYTES)
        except (OSError, EOFError, wave.Error):
            pass
    return None


def load_hold_music(directory: Path):
    custom = read_hold_music(directory / "sip-hold.wav")
    if custom:
        return custom
    # Original quiet four-chord loop, no dependency on downloadable audio.
    audio = bytearray()
    for chord in ((48, 55, 60, 64), (45, 52, 57, 60), (41, 48, 53, 57), (43, 50, 55, 59)):
        freqs = [440 * 2 ** ((note - 69) / 12) for note in chord]
        for i in range(16000):
            t = i / 8000
            fade = max(0, min(1, t * 10, (2 - t) * 7))
            sample = sum(math.sin(2 * math.pi * freq * t) for freq in freqs)
            audio.extend(struct.pack("<h", int(fade * sample * 500)))
    return bytes(audio)


async def read_packet(reader):
    kind, length = struct.unpack("!BH", await reader.readexactly(3))
    if length > 3200:
        raise ValueError("Invalid AudioSocket payload")
    return kind, await reader.readexactly(length)


@dataclass
class Call:
    id: str
    number: int
    writer: asyncio.StreamWriter
    music: bytes
    caller_number: str = ""
    since: float = field(default_factory=time.monotonic)
    from_caller: bytearray = field(default_factory=bytearray)
    to_caller: bytearray = field(default_factory=bytearray)
    cursor: int = 0
    ready_for_host: bool = False


class PhoneQueue:
    def __init__(self, music):
        self.music = music
        self.calls = {}
        self.sequence = 0
        self.active_id = ""
        self.studio = None
        self.screens = {}
        self.version = 0

    def _bump(self):
        self.version += 1

    def snapshot(self, desk=None):
        return {
            "calls": [
                {
                    "id": call.id,
                    "label": call.caller_number or f"Anrufer {call.number}",
                    "caller_number": call.caller_number,
                    "waiting_seconds": int(time.monotonic() - call.since),
                    "live": call.id == self.active_id,
                    "screening": call.id in self.screens.values(),
                    "screening_mine": desk is not None and self.screens.get(desk) == call.id,
                    "ready_for_host": call.ready_for_host,
                }
                for call in self.calls.values()
            ]
        }

    def hold(self):
        previous = self.calls.get(self.active_id)
        if not self.active_id:
            return
        self.active_id = ""
        if previous:
            previous.from_caller.clear()
            previous.to_caller.clear()
            previous.since = time.monotonic()
        self._bump()

    def take(self, call_id: str) -> bool:
        call = self.calls.get(call_id)
        if not call or call_id in self.screens.values():
            return False
        if self.active_id == call_id:
            return True
        if self.active_id:
            self.hold()
        call.from_caller.clear()
        call.to_caller.clear()
        self.active_id = call_id
        call.ready_for_host = False
        self._bump()
        return True

    def stop_screen(self, desk, handoff=False):
        call = self.calls.get(self.screens.pop(desk, ""))
        if call:
            call.from_caller.clear()
            call.to_caller.clear()
            call.ready_for_host = handoff
            call.since = time.monotonic()
        self._bump()

    def start_screen(self, desk, call_id):
        if call_id == self.active_id or call_id in self.screens.values():
            return
        self.stop_screen(desk)
        self.calls[call_id].ready_for_host = False
        self.screens[desk] = call_id
        self._bump()

    async def accept_call(self, reader, writer, call_id, music, caller_number="", line_limit=16):
        call = None
        try:
            if call_id in self.calls:
                return
            channel_id = int(call_id[:8], 16)
            if len(self.calls) >= line_limit:
                print(f'SIP-Queue: Kanal {channel_id}, Anruf abgewiesen: alle {line_limit} Leitungen belegt.', flush=True)
                return
            self.sequence += 1
            call = Call(call_id, self.sequence, writer, music or self.music, caller_number=caller_number)
            self.calls[call_id] = call
            print(f'SIP-Queue: Kanal {channel_id}, Warteliste {len(self.calls)}/{line_limit}.', flush=True)
            self._bump()
            tasks = [
                asyncio.create_task(self.receive_phone(reader, call)),
                asyncio.create_task(self.send_phone(call)),
            ]
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        except (asyncio.IncompleteReadError, OSError, ValueError, TimeoutError):
            pass
        finally:
            if call:
                if self.active_id == call.id:
                    self.hold()
                for desk, screened_id in list(self.screens.items()):
                    if screened_id == call.id:
                        self.stop_screen(desk)
                self.calls.pop(call.id, None)
                self._bump()
            writer.close()
            with contextlib.suppress(OSError, TimeoutError):
                await asyncio.wait_for(writer.wait_closed(), 2)

    async def receive_phone(self, reader, call):
        while True:
            kind, payload = await read_packet(reader)
            if kind in (0, 255):
                return
            if kind == 16 and len(payload) % 2 == 0 and (call.id == self.active_id or call.id in self.screens.values()):
                call.from_caller.extend(payload)
                del call.from_caller[:max(0, len(call.from_caller) - PCM_BYTES * 8)]

    async def send_phone(self, call):
        loop = asyncio.get_running_loop()
        tick = loop.time()
        while call.id == self.active_id or call.id in self.screens.values() or time.monotonic() - call.since < MAX_WAIT_SECONDS:
            if call.id == self.active_id or call.id in self.screens.values():
                chunk = bytes(call.to_caller[:PCM_BYTES]).ljust(PCM_BYTES, b"\0")
                del call.to_caller[:PCM_BYTES]
            else:
                chunk = call.music[call.cursor:call.cursor + PCM_BYTES]
                call.cursor = (call.cursor + PCM_BYTES) % len(call.music)
            call.writer.write(struct.pack("!BH", 16, PCM_BYTES) + chunk)
            await asyncio.wait_for(call.writer.drain(), 2)
            tick = max(tick + 0.02, loop.time())
            await asyncio.sleep(max(0, tick - loop.time()))

    async def close(self):
        self.hold()
        for call in list(self.calls.values()):
            call.writer.close()


def install_phone_queue(app, database, require_live_channel, data_dir, live_ready_paths, authorize_crew=None):
    def line_limit(channel_id):
        db = database()
        try:
            return phone_line_limit(db, channel_id)
        finally:
            db.close()
    def configured(channel_id):
        db = database()
        try:
            with db:
                return sip_enabled(db, channel_id)
        finally:
            db.close()

    callers = {}

    @app.post("/internal/sip/caller-info", status_code=204)
    async def sip_caller_info(request: Request):
        key = os.getenv("SAL_SIP_CONFIG_KEY", "")
        if not gateway_enabled() or not hmac.compare_digest(
            request.headers.get("authorization", "").encode(),
            ("Bearer " + key).encode(),
        ):
            raise HTTPException(403)
        body = await request.json()
        raw_id = str(body.get("call_id", "")).strip()
        raw_num = re.sub(r"[^0-9+*#]", "", str(body.get("caller_number", "")))[:32]
        if not raw_id or not raw_num:
            return
        try:
            call_id = uuid.UUID(raw_id).hex
        except ValueError:
            return
        now = time.monotonic()
        for old_id in [k for k, (ts, _) in callers.items() if now - ts > 300]:
            callers.pop(old_id, None)
        callers[call_id] = (now, raw_num)
        queues = getattr(app.state, "phone_queues", None) or {}
        for queue in queues.values():
            existing = queue.calls.get(call_id)
            if existing:
                existing.caller_number = raw_num
                queue._bump()
                break

    @app.on_event("startup")
    async def start_phones():
        if not gateway_enabled():
            return
        host = os.environ["SAL_SIP_GATEWAY_HOST"]
        music = load_hold_music(data_dir())
        queues = {}

        async def route_call(reader, writer):
            try:
                peer = writer.get_extra_info("peername")
                addresses = await asyncio.wait_for(
                    asyncio.get_running_loop().getaddrinfo(
                        host, None, family=socket.AF_INET, type=socket.SOCK_STREAM
                    ),
                    3,
                )
                allowed_ips = {str(ipaddress.ip_address(row[4][0])) for row in addresses}
                if not peer or str(ipaddress.ip_address(peer[0])) not in allowed_ips:
                    print(f"SIP-Queue: Verbindung von {peer} abgelehnt (erlaubt: {sorted(allowed_ips)}).", flush=True)
                    return
                kind, payload = await asyncio.wait_for(read_packet(reader), 5)
                if kind != 1 or len(payload) != 16:
                    print(f"SIP-Queue: Ungültiger AudioSocket-Header (kind={kind}, len={len(payload)}).", flush=True)
                    return
                channel_id = int.from_bytes(payload[:4], "big")
                if not await asyncio.to_thread(configured, channel_id):
                    print(f"SIP-Queue: Kanal {channel_id} hat keinen aktiven SIP-Anschluss.", flush=True)
                    return
                call_id = uuid.UUID(bytes=payload).hex
                caller_entry = callers.pop(call_id, None)
                caller_number = caller_entry[1] if caller_entry else ""
                queue = queues.setdefault(channel_id, PhoneQueue(music))
                custom_music = await asyncio.to_thread(
                    read_hold_music, hold_music_path(data_dir(), channel_id)
                )
                limit = await asyncio.to_thread(line_limit, channel_id)
                await queue.accept_call(reader, writer, call_id, custom_music, caller_number=caller_number, line_limit=limit)
            except (asyncio.IncompleteReadError, OSError, ValueError, TimeoutError):
                pass
            finally:
                writer.close()
                with contextlib.suppress(OSError, TimeoutError):
                    await asyncio.wait_for(writer.wait_closed(), 2)

        app.state.phone_server = await asyncio.start_server(route_call, "0.0.0.0", 9019, limit=16384)
        app.state.phone_queues = queues
        app.state.phone_music = music

    @app.on_event("shutdown")
    async def stop_phones():
        server = getattr(app.state, "phone_server", None)
        if server:
            server.close()
            await server.wait_closed()
            await asyncio.gather(*(queue.close() for queue in app.state.phone_queues.values()))

    @app.websocket("/studio/live/phone/{channel_id}")
    async def studio_phone(websocket: WebSocket, channel_id: int, desk: bool = False):
        queues = getattr(app.state, "phone_queues", None)
        try:
            origin = urlsplit(websocket.headers.get("origin", ""))
            same_origin = (
                origin.scheme in {"http", "https"}
                and origin.netloc.lower() == websocket.headers.get("host", "").lower()
            )
        except ValueError:
            same_origin = False
        if not same_origin:
            await websocket.close(code=1008)
            return
        def authorize():
            if desk:
                if not authorize_crew:
                    raise HTTPException(403)
                authorize_crew(websocket, channel_id, 'phone')
            else:
                require_live_channel(websocket, channel_id)
        try:
            await asyncio.to_thread(authorize)
        except HTTPException:
            await websocket.close(code=1008)
            return
        if queues is None:
            await websocket.accept()
            await websocket.close(code=4403)
            return
        if not await asyncio.to_thread(configured, channel_id):
            await websocket.accept()
            await websocket.close(code=4404)
            return
        gateway = queues.setdefault(channel_id, PhoneQueue(app.state.phone_music))
        if not desk and gateway.studio is not None:
            await websocket.accept()
            await websocket.close(code=4409)
            return
        if not desk:
            gateway.studio = websocket
        try:
            await websocket.accept()
            async with asyncio.TaskGroup() as group:
                group.create_task(send_studio(websocket, gateway, desk))
                group.create_task(
                    receive_studio(websocket, gateway, channel_id, authorize, configured, desk)
                )
        except* (WebSocketDisconnect, OSError, RuntimeError, HTTPException, TimeoutError):
            pass
        finally:
            if desk:
                gateway.stop_screen(websocket)
            else:
                gateway.hold()
                gateway.studio = None
            with contextlib.suppress(RuntimeError, OSError, WebSocketDisconnect):
                await websocket.close()


async def send_studio(websocket, gateway, desk=False):
    last_status = 0.0
    last_version = -1
    while True:
        now = time.monotonic()
        if now - last_status >= 1.0 or last_version != gateway.version:
            await asyncio.wait_for(websocket.send_json(gateway.snapshot(websocket if desk else None)), 2)
            last_status = now
            last_version = gateway.version
        call = gateway.calls.get(gateway.screens.get(websocket) if desk else gateway.active_id)
        if call and call.from_caller:
            data = bytes(call.from_caller)
            call.from_caller.clear()
            await asyncio.wait_for(websocket.send_bytes(bytes.fromhex(call.id) + data), 2)
        await asyncio.sleep(0.02)


async def receive_studio(websocket, gateway, channel_id, authorize, configured, desk=False):
    last_check = time.monotonic()
    while True:
        try:
            message = await asyncio.wait_for(websocket.receive(), 5)
        except TimeoutError:
            message = {}
        if time.monotonic() - last_check >= 10:
            if not await asyncio.to_thread(configured, channel_id):
                raise WebSocketDisconnect(code=1008)
            await asyncio.to_thread(authorize)
            last_check = time.monotonic()
        if message.get("type") == "websocket.disconnect":
            raise WebSocketDisconnect()
        data = message.get("bytes")
        if data:
            call = gateway.calls.get(gateway.screens.get(websocket) if desk else gateway.active_id)
            if (
                call
                and 16 < len(data) <= 16 + PCM_BYTES * 8
                and len(data) % 2 == 0
                and data[:16].hex() == call.id
            ):
                call.to_caller.extend(data[16:])
                del call.to_caller[:max(0, len(call.to_caller) - PCM_BYTES * 8)]
            continue
        command, _, call_id = (message.get("text") or "").partition(" ")
        if not command:
            continue
        await asyncio.to_thread(authorize)
        call = gateway.calls.get(call_id)
        if not call:
            continue
        if desk:
            if command == "screen":
                gateway.start_screen(websocket, call_id)
            elif command in {"hold", "handoff"} and gateway.screens.get(websocket) == call_id:
                gateway.stop_screen(websocket, handoff=command == "handoff")
            elif command == "hangup" and gateway.active_id != call_id and (
                call_id not in gateway.screens.values() or gateway.screens.get(websocket) == call_id
            ):
                if gateway.screens.get(websocket) == call_id:
                    gateway.stop_screen(websocket)
                call.writer.close()
            continue
        if command == "take":
            gateway.take(call_id)
        elif command == "hold" and gateway.active_id == call_id:
            gateway.hold()
        elif command == "hangup" and call_id not in gateway.screens.values():
            if gateway.active_id == call_id:
                gateway.hold()
            call.writer.close()
