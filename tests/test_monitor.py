import socket
import socketserver
from pathlib import Path
import tempfile
import threading
import time
import unittest

from droidlatch.config import Device
from droidlatch.probe import AUTH, CNXN, DeviceMonitor, HEADER, adb_probe, packet
from droidlatch.store import Store


class Android(socketserver.StreamRequestHandler):
    def handle(self):
        got = self.rfile.read(HEADER.size)
        if len(got) != HEADER.size:
            return
        message, version, maximum, size, checksum, _ = HEADER.unpack(got)
        banner = self.rfile.read(size)
        self.server.request_message = message, version, maximum, banner, checksum
        self.request.sendall(self.server.reply)


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Android)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.server.reply = packet(AUTH, 1, 0, b"t" * 20)
        t = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        t.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def test_adb_handshake_rejects_plain_listener_noauth_and_corruption(self):
        self.assertTrue(adb_probe(self.port))
        self.assertEqual(self.server.request_message, (CNXN, 0x01000000, 4096, b"host::\0", sum(b"host::\0")))
        for invalid in (b"", b"hello", packet(CNXN, 0x01000000, 4096, b"device::"),
                        packet(AUTH, 1, 0, b"short"), packet(AUTH, 1, 0, b"t" * 20)[:-1] + b"X"):
            self.server.reply = invalid
            self.assertFalse(adb_probe(self.port))
        unbound = socket.socket()
        self.addCleanup(unbound.close)
        unbound.bind(("127.0.0.1", 0))
        self.assertFalse(adb_probe(unbound.getsockname()[1]))

    def test_last_online_survives_disconnect_and_restart(self):
        def wait_for(predicate):
            deadline = time.monotonic() + 3
            while not predicate():
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.02)

        with tempfile.TemporaryDirectory() as temp:
            store = Store(Path(temp) / "test.sqlite", 25000, 25008)
            devices = {"phone": Device("phone", "test", self.port)}
            probe = DeviceMonitor(devices, store, interval=0.03)
            probe.start()
            try:
                wait_for(lambda: "phone" in store.last_seen())
                self.assertEqual(probe.snapshot()["phone"]["state"], "online")
                self.server.reply = b""
                wait_for(lambda: probe.snapshot()["phone"]["state"] == "offline")
                last = store.last_seen()["phone"]
                self.assertEqual(probe.snapshot()["phone"]["last_seen"], last)
                self.assertFalse(store.settings()["enabled"])
            finally:
                probe.close()
            self.assertEqual(DeviceMonitor(devices, store).snapshot()["phone"],
                             {"state": "unknown", "last_seen": last, "checked_at": None})

    def test_manual_refresh_checks_one_device_without_waiting_for_scheduler(self):
        with tempfile.TemporaryDirectory() as temp:
            store = Store(Path(temp) / "test.sqlite", 25000, 25008)
            devices = {"phone": Device("phone", "test", self.port), "other": Device("other", "other", self.port)}
            monitor = DeviceMonitor(devices, store)
            first = monitor.refresh("phone")
            self.assertEqual(first["state"], "online")
            self.assertGreater(first["checked_at"], 0)
            self.assertEqual(monitor.snapshot()["other"]["state"], "unknown")
            self.assertEqual(store.last_seen(), {"phone": first["last_seen"]})
            self.server.reply = b""
            second = monitor.refresh("phone")
            self.assertEqual(second["state"], "offline")
            self.assertGreaterEqual(second["checked_at"], first["checked_at"])
            self.assertIsNone(monitor.refresh("not-present"))
