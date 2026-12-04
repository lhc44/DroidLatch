"""Opt-in trusted-network ingress for Android's existing TLS ADB pairing.

No legacy fallback, no public listener or automatic pairing. Only Android can
authenticate the ADB key inside TLS; this mode offers global stop, not per-key
dashboard revocation.
"""
from ipaddress import IPv4Address
import socket
import threading

from .gateway import close_socket
from .probe import CNXN, HEADER, STLS
from .relay import forward, read_exact


class NativeEndpoint:
    def __init__(self, config, target):
        self.config, self.target = config, target
        self.lock = threading.RLock()
        self.enabled = False
        self.stopped = threading.Event()
        self.streams = set()
        self.socket = socket.create_server((config.bind, config.port), backlog=8)
        self.socket.settimeout(0.5)
        self.thread = threading.Thread(target=self._listen, daemon=True, name="native-adb-tls")
        self.thread.start()

    def set_enabled(self, enabled):
        with self.lock:
            self.enabled = bool(enabled)
            if not self.enabled:
                for stream in self.streams:
                    for sock in stream:
                        close_socket(sock)

    def _listen(self):
        while not self.stopped.is_set():
            try:
                conn, peer = self.socket.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with self.lock:
                if not self.enabled or IPv4Address(peer[0]) not in self.config.source or len(self.streams) >= 8:
                    close_socket(conn)
                    continue
                upstream = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                stream = (conn, upstream)
                self.streams.add(stream)
            threading.Thread(target=self._access, args=(stream,), daemon=True).start()

    def _access(self, stream):
        client, phone = stream
        try:
            h = read_exact(client, HEADER.size)
            command, version, _, length, checksum, magic = HEADER.unpack(h)
            if command != CNXN or not 1 <= length <= 8192 or magic != CNXN ^ 0xffffffff:
                return
            banner = read_exact(client, length)
            if not banner.startswith(b"host::") or (version == 0x01000000 and sum(banner) != checksum):
                return
            phone.settimeout(3)
            phone.connect(("127.0.0.1", self.target))
            phone.sendall(h + banner)
            response = read_exact(phone, HEADER.size)
            if HEADER.unpack(response) != (STLS, 0x01000000, 0, 0, 0, STLS ^ 0xffffffff):
                return
            client.sendall(response)
            forward(client, phone)
        except (OSError, ValueError):
            pass
        finally:
            for sock in stream:
                close_socket(sock)
            with self.lock:
                self.streams.discard(stream)

    def close(self):
        self.stopped.set()
        self.set_enabled(False)
        close_socket(self.socket)
        self.thread.join(0.7)
