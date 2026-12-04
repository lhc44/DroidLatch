"""Check the private FRP visitor all the way to ADB, without a key or shell command."""
from concurrent.futures import ThreadPoolExecutor
import logging
import socket
import struct
import threading
import time


HEADER = struct.Struct("<6I")
CNXN = int.from_bytes(b"CNXN", "little")
AUTH = int.from_bytes(b"AUTH", "little")
STLS = int.from_bytes(b"STLS", "little")
TIMEOUT = 2.0
INTERVAL = 120


def packet(command, arg0, arg1, payload):
    return HEADER.pack(command, arg0, arg1, len(payload), sum(payload), command ^ 0xffffffff) + payload


def adb_probe(port, transport="legacy", host="127.0.0.1"):
    # A TCP connect alone can succeed on a visitor even while the phone is unavailable.
    deadline = time.monotonic() + TIMEOUT
    try:
        with socket.create_connection((host, port), TIMEOUT) as sock:
            def read_exact(size):
                data = bytearray()
                while len(data) < size:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError()
                    sock.settimeout(remaining)
                    chunk = sock.recv(size - len(data))
                    if not chunk:
                        raise ConnectionError()
                    data.extend(chunk)
                return data

            sock.sendall(packet(CNXN, 0x01000000, 4096, b"host::\x00"))
            cmd, arg0, arg1, length, checksum, magic = HEADER.unpack(read_exact(HEADER.size))
            if transport == "native-tls":
                return (cmd, arg0, arg1, length, checksum, magic) == (STLS, 0x01000000, 0, 0, 0, STLS ^ 0xffffffff)
            if cmd != AUTH or arg0 != 1 or arg1 != 0 or length != 20 or magic != AUTH ^ 0xffffffff:
                return False
            return sum(read_exact(length)) == checksum
    except OSError:
        return False


class DeviceMonitor:
    def __init__(self, devices, store, interval=INTERVAL, probe=adb_probe):
        self.devices, self.store, self.interval, self.probe = devices, store, interval, probe
        self.lock, self.stopped = threading.Lock(), threading.Event()
        self.wakeup = threading.Event()
        known = store.last_seen()
        self.status = {ident: {"state": "unknown", "last_seen": known.get(ident), "checked_at": None} for ident in devices}
        self.inflight = {}
        self.manual_slots = threading.BoundedSemaphore(4)
        self.thread = threading.Thread(target=self._loop, name="device-monitor", daemon=True)

    def snapshot(self):
        with self.lock:
            return {ident: info.copy() for ident, info in self.status.items()}

    def update_devices(self, devices):
        with self.lock:
            if self.devices == devices:
                return
            known = self.store.last_seen()
            self.status = {ident: self.status[ident] if self.devices.get(ident) == device
                           else {"state": "unknown", "last_seen": known.get(ident), "checked_at": None}
                           for ident, device in devices.items()}
            self.devices = dict(devices)
        self.wakeup.set()

    def _check(self, ident, device, *, wait=False):
        with self.lock:
            if self.stopped.is_set() or self.devices.get(ident) != device:
                return
            job = self.inflight.get(ident)
            owner = not job or job[0] != device
            if owner:
                job = self.inflight[ident] = (device, threading.Event())
        if not owner:
            if wait and not job[1].wait(TIMEOUT + 1):
                raise TimeoutError("ADB probe exceeded deadline")
            return
        try:
            ok = self.probe(device.port) if device.transport == "legacy" else self.probe(device.port, device.transport)
            with self.lock:
                if self.devices.get(ident) != device or self.inflight.get(ident) is not job:
                    return
                info = self.status[ident]
                info["state"] = "online" if ok else "offline"
                info["checked_at"] = time.time_ns() // 1_000_000
                if ok:
                    info["last_seen"] = info["checked_at"] // 1000
                    return ident, info["last_seen"]
        finally:
            with self.lock:
                if self.inflight.get(ident) is job:
                    del self.inflight[ident]
                job[1].set()

    def refresh(self, ident):
        with self.lock:
            dev = self.devices.get(ident)
        if not dev:
            return None
        if not self.manual_slots.acquire(False):
            raise TimeoutError("ADB probes are busy")
        try:
            result = self._check(ident, dev, wait=True)
            if result and not self.stopped.is_set():
                try:
                    self.store.save_last_seen({result[0]: result[1]})
                except Exception:
                    logging.exception("Saving DroidLatch device status failed")
            with self.lock:
                return self.status[ident].copy() if self.devices.get(ident) == dev else None
        finally:
            self.manual_slots.release()

    def _loop(self):
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="device-probe") as pool:
            while not self.stopped.is_set():
                self.wakeup.clear()
                with self.lock:
                    items = list(self.devices.items())
                work = [pool.submit(self._check, ident, dev) for ident, dev in items]
                healthy = dict(result for check in work if (result := check.result()) is not None)
                if healthy and not self.stopped.is_set():
                    try:
                        self.store.save_last_seen(healthy)
                    except Exception:
                        logging.exception("Saving DroidLatch device status failed")
                self.wakeup.wait(self.interval)

    def start(self):
        self.thread.start()

    def close(self):
        self.stopped.set()
        self.wakeup.set()
        self.thread.join(TIMEOUT + 0.25)
