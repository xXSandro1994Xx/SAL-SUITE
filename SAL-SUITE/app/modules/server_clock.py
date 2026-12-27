import re
import secrets
import socket
import struct
import time
from datetime import datetime, time as midnight, timedelta
from threading import Lock
from zoneinfo import ZoneInfo


DEFAULT_ZONE = "UTC"
NTP_EPOCH = 2_208_988_800
NTP_REFRESH_SECONDS = 300
NTP_RETRY_SECONDS = 60
NTP_HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?|[0-9A-Fa-f:]+")


def query_ntp(host):
    address = socket.getaddrinfo(host, 123, type=socket.SOCK_DGRAM)[0]
    request = bytearray(48)
    request[0] = 0x23
    request[40:48] = secrets.token_bytes(8)
    with socket.socket(address[0], socket.SOCK_DGRAM) as client:
        client.settimeout(1)
        client.connect(address[4])
        sent = time.monotonic()
        client.send(request)
        response = client.recv(512)
        received = time.monotonic()
    if (len(response) < 48 or response[0] >> 6 == 3 or response[0] & 7 != 4
            or not 1 <= response[1] <= 15 or response[24:32] != request[40:48]
            or response[40:48] == bytes(8)):
        raise ValueError("Ungültige NTP-Antwort")
    seconds, fraction = struct.unpack_from("!II", response, 40)
    now = time.time()
    timestamp = seconds - NTP_EPOCH + fraction / 2**32
    timestamp += round((now - timestamp) / 2**32) * 2**32
    return timestamp + (received - sent) / 2, received


class ServerClock:
    def __init__(self):
        self.lock = Lock()
        self.host = ""
        self.next_sync = 0
        self.sample = None
        self.status = ""

    def read(self, zone, host):
        with self.lock:
            now = time.monotonic()
            if host != self.host:
                self.host = host
                self.sample = None
                self.next_sync = 0
            if host and now >= self.next_sync:
                try:
                    self.sample = query_ntp(host)
                    self.status = "Mit dem Zeitserver synchronisiert"
                    self.next_sync = time.monotonic() + NTP_REFRESH_SECONDS
                except (OSError, ValueError):
                    self.status = "Zeitserver nicht erreichbar. Die Systemuhr wird verwendet."
                    self.sample = None
                    self.next_sync = time.monotonic() + NTP_RETRY_SECONDS
            if self.sample:
                instant, sampled_at = self.sample
                timestamp = instant + time.monotonic() - sampled_at
            else:
                timestamp = time.time()
            return datetime.fromtimestamp(timestamp, zone), self.status if host else "Systemuhr"


def display_time(value, zone):
    # Existing database timestamps use the operating system's local time.
    return value.astimezone(zone)


def storage_time(value):
    return value.astimezone().replace(tzinfo=None)


def day_start(day, zone):
    try:
        return storage_time(datetime.combine(day, midnight.min, zone))
    except OverflowError:
        return datetime.min if day == datetime.min.date() else datetime.max


server_clock = ServerClock()
