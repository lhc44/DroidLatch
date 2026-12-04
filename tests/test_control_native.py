from dataclasses import replace
import http.client
from ipaddress import IPv4Network
from pathlib import Path
import re
import socket
import socketserver
import struct
import unittest
from urllib.parse import urlencode

from droidlatch.config import BridgeConnection, ControlConfig, Device, NativeConfig
from droidlatch.control import PNG, PhoneControl, input_argv
from droidlatch.native import NativeEndpoint
from droidlatch.probe import AUTH, CNXN, HEADER, STLS, adb_probe, packet
from droidlatch.relay import read_exact
from droidlatch.store import PolicyError
from droidlatch.web import Web
from tests import test_droidlatch as fixtures


class Phone:
    def __init__(self):
        self.enabled = False
        self.sent = []
        self.authorization = []
        self.paired = []

    def set_enabled(self, enabled):
        self.enabled = enabled

    def set_blocked(self, devices):
        self.blocked = frozenset(devices)

    def screen(self, device):
        if not self.enabled:
            raise PolicyError("disabled")
        return b"test image"

    def input(self, device, data):
        if not self.enabled:
            raise PolicyError("disabled")
        self.sent.append((device.id, input_argv(data)))

    def request_authorization(self, device):
        self.authorization.append(device.id)
        return False

    def pair(self, device, code):
        self.paired.append((device.id, code))


class ControlDaemon(PhoneControl):
    image = PNG + b"\x00\x00\x00\rIHDR" + struct.pack(">II", 720, 1280)

    def __init__(self):
        super().__init__(ControlConfig(Path("adb"), Path("key"), 15037))
        self.state = b"unauthorized"
        self.commands = []
        self.pairs = []

    def _run(self, ident, argv, timeout=5, *, input_data=None):
        self.commands.append(argv)
        if argv == ["devices"]:
            return 0, b"List of devices attached\n127.0.0.1:15555\t" + self.state + b"\n"
        if argv[0] == "pair":
            self.pairs.append((argv, input_data))
            return 0, b"Enter pairing code: Successfully paired to private backend"
        return 0, self.image if "screencap" in argv else b""


class NativePhone(socketserver.StreamRequestHandler):
    def handle(self):
        header = self.rfile.read(HEADER.size)
        if len(header) != HEADER.size:
            return
        self.rfile.read(HEADER.unpack(header)[3])
        self.request.sendall(self.server.response)
        try:
            rest = self.request.recv(64)
            if rest:
                self.request.sendall(rest)
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            pass


class ControlTests(unittest.TestCase):
    def test_native_pair_uses_only_registered_loopback_endpoint_and_stdin(self):
        daemon = ControlDaemon()
        bridge = BridgeConnection("example.invalid", 20100, 15801)
        target = Device("new", "new", 15555, "native-tls", bridge)
        daemon.set_enabled(True)
        with self.assertRaisesRegex(PolicyError, "临时配对通道"):
            daemon.pair(replace(target, bridge=None), "987654")
        for bad in ("", "１２３４５６", "123456;ls", "00000"):
            with self.assertRaisesRegex(PolicyError, "6 位"):
                daemon.pair(target, bad)
        daemon.pair(target, "012345")
        self.assertEqual(daemon.pairs, [(["pair", "127.0.0.1:15801"], b"012345\n")])
    def test_reachable_but_unauthorized_has_actionable_error_and_targeted_retry(self):
        phone = Device("phone", "fixture", 15555)
        daemon = ControlDaemon()
        daemon.set_enabled(True)
        with self.assertRaisesRegex(PolicyError, "尚未授权网页控制"):
            daemon.screen(phone)
        self.assertEqual(daemon.commands, [["devices"]])
        self.assertFalse(daemon.request_authorization(phone))
        self.assertIn(["disconnect", "127.0.0.1:15555"], daemon.commands)
        self.assertIn(["connect", "127.0.0.1:15555"], daemon.commands)
        before = daemon.commands.count(["disconnect", "127.0.0.1:15555"])
        daemon.state = b"device"
        self.assertTrue(daemon.request_authorization(phone))
        self.assertEqual(before, daemon.commands.count(["disconnect", "127.0.0.1:15555"]))
        self.assertEqual(daemon.screen(phone), ControlDaemon.image)
        with self.assertRaisesRegex(PolicyError, "先完成配对"):
            daemon.request_authorization(replace(phone, transport="native-tls"))

    def test_allowlist_no_user_shell(self):
        self.assertEqual(input_argv({"operation": "back"}), ["shell", "input", "keyevent", "KEYCODE_BACK"])
        for wrong in ({"operation": "shell"}, {"operation": "tap", "x": "99;pwd", "y": "1"},
                      {"operation": "swipe", "x": "1", "y": "2", "x2": "3", "y2": "4", "duration": "9999"}):
            with self.subTest(wrong=wrong), self.assertRaises(PolicyError):
                input_argv(wrong)

    def test_web_control_requires_admin_host_csrf_and_access_switch(self):
        fixture = fixtures.AccessTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.addCleanup(fixture.tearDown)
        s = fixture.service
        s.control = phone = Phone()
        web = Web(s)
        fixtures.worker(web)
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        port = web.server_address[1]
        origin = f"http://127.0.0.1:{port}"
        s.c = replace(s.c, origin=origin)

        def req(path, form=None, cookie=None, host=None):
            client = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            headers = {"Host": host or f"127.0.0.1:{port}"}
            if cookie:
                headers["Cookie"] = cookie
            if form is not None:
                headers.update({"Origin": origin, "Content-Type": "application/x-www-form-urlencoded"})
            try:
                client.request("POST" if form is not None else "GET", path,
                               urlencode(form) if form is not None else None, headers)
                response = client.getresponse()
                return response.status, dict(response.getheaders()), response.read()
            finally:
                client.close()

        self.assertEqual(req("/control")[0], 401)
        self.assertEqual(req("/control/screen?device=test")[0], 401)
        self.assertEqual(req("/control/video?device=test")[0], 401)
        _, hdr, _ = req("/login", {"password": "long-test-password-123"})
        cookie = hdr["Set-Cookie"].split(";", 1)[0]
        self.assertEqual(req("/control", cookie=cookie, host="other.invalid")[0], 404)
        _, _, body = req("/control", cookie=cookie)
        csrf = re.search(br'data-csrf="([^"]+)"', body)[1].decode()
        self.assertEqual(req("/control/screen?device=test", cookie=cookie)[0], 400)
        s.mutate("enabled", {"value": "1"})
        self.assertEqual(req("/control/screen?device=test", cookie=cookie)[2], b"test image")
        form = {"operation": "tap", "x": "12", "y": "40", "device": "test"}
        self.assertEqual(req("/control/input", form, cookie)[0], 403)
        self.assertEqual(req("/control/input", dict(form, csrf=csrf), cookie)[0], 200)
        self.assertEqual(phone.sent, [("test", ["shell", "input", "tap", "12", "40"])])
        approve = {"device": "test", "operation": "request-authorization"}
        self.assertEqual(req("/control/input", approve, cookie)[0], 403)
        self.assertEqual(req("/control/input", dict(approve, csrf=csrf), cookie)[0], 200)
        self.assertEqual(phone.authorization, ["test"])
        _, _, dashboard = req("/", cookie=cookie)
        self.assertIn(b'href="/control"', dashboard)
        self.assertIn(b'href="/control?device=test"', dashboard)
        status, _, sign_in = req("/control?device=test")
        self.assertEqual(status, 401)
        self.assertIn(b'name="device" value="test"', sign_in)
        status, hdr, _ = req("/login", {"password": "long-test-password-123", "next": "control", "device": "test"})
        self.assertEqual((status, hdr["Location"]), (303, "/control?device=test"))
        self.assertIn(b'<option value="test" selected', req("/control?device=test", cookie=cookie)[2])
        s.mutate("device-pause", {"id": "test"})
        self.assertEqual(phone.blocked, {"test"})
        self.assertEqual(req("/control/screen?device=test", cookie=cookie)[0], 400)
        self.assertEqual(req("/control/video?device=test", cookie=cookie)[0], 400)
        self.assertEqual(req("/control/input", dict(form, csrf=csrf), cookie)[0], 400)
        self.assertNotIn(b'<option value="test"', req("/control", cookie=cookie)[2])
        s.mutate("device-resume", {"id": "test"})
        self.assertEqual(phone.blocked, set())
        self.assertEqual(req("/control/screen?device=test", cookie=cookie)[2], b"test image")
        s.mutate("enabled", {"value": "0"})
        self.assertEqual(req("/control/input", dict(form, csrf=csrf), cookie)[0], 400)
        s.c = replace(s.c, allow_insecure_public_http=True)
        self.assertEqual(req("/control", cookie=cookie)[0], 404)

        s.c = replace(s.c, control=ControlConfig(fixture.dir / "adb", fixture.dir / "key", 15037, 0))
        private = Web(s, private=True)
        fixtures.worker(private)
        self.addCleanup(private.server_close)
        self.addCleanup(private.shutdown)
        self.assertEqual(req("/control", cookie=cookie)[0], 404)
        s.c = replace(s.c, control=replace(s.c.control, allow_public_http=True))
        self.assertEqual(req("/control")[0], 401)
        self.assertEqual(req("/control/screen?device=test")[0], 401)
        self.assertEqual(req("/control", cookie=cookie)[0], 200)
        self.assertEqual(req("/control", cookie=cookie, host="unexpected.invalid")[0], 404)
        self.assertEqual(req("/control/input", dict(form, csrf=csrf))[0], 403)
        s.mutate("enabled", {"value": "1"})
        self.assertEqual(req("/control/input", dict(form, csrf=csrf), cookie)[0], 200)

        def private_req(path, form=None, headers=None):
            con = http.client.HTTPConnection(*private.server_address, timeout=3)
            try:
                data = None if form is None else urlencode(form)
                custom = dict(headers or {})
                if form is not None:
                    custom.update({"Origin": f"http://127.0.0.1:{private.server_port}",
                                   "Content-Type": "application/x-www-form-urlencoded"})
                con.request("GET" if form is None else "POST", path, body=data, headers=custom)
                response = con.getresponse()
                return response.status, dict(response.getheaders()), response.read()
            finally:
                con.close()

        self.assertEqual(private_req("/control", headers={"Cookie": cookie})[0], 401)
        self.assertEqual(private_req("/control", headers={"Host": "other.invalid"})[0], 400)
        status, _, direct = private_req("/control")
        self.assertEqual(status, 401)
        self.assertIn(b'name="next" value="control"', direct)
        status, hdr, _ = private_req("/login", {"password": "long-test-password-123", "next": "control"})
        self.assertEqual(status, 303)
        self.assertEqual(hdr["Location"], "/control")
        inside = hdr["Set-Cookie"].split(";", 1)[0]
        self.assertTrue(inside.startswith("dl_private="))
        status, _, view = private_req("/control", headers={"Cookie": inside})
        self.assertEqual(status, 200)
        self.assertIn(b"data-fullscreen-screen", view)
        self.assertIn(b"data-control-tab", view)
        native = replace(s.devices["test"], id="native", transport="native-tls",
                         bridge=BridgeConnection("fixture.invalid", 20100, 15801))
        s.devices = {**s.devices, native.id: native}
        _, _, control = req("/control?device=native", cookie=cookie)
        self.assertNotIn(b'data-pair="1"', control)
        pending = {"device": "native", "operation": "pair-adb", "pairing_code": "123456"}
        self.assertEqual(req("/control/input", dict(pending, csrf=csrf), cookie)[0], 403)
        self.assertEqual(phone.paired, [])
        status, _, control = private_req("/control?device=native", headers={"Cookie": inside})
        self.assertEqual(status, 200)
        self.assertIn(b'data-pair="1"', control)
        self.assertIn(b'data-native-pair', control)
        token = re.search(rb'data-csrf="([^"]+)"', control).group(1).decode()
        self.assertEqual(private_req("/control/input", pending, headers={"Cookie": inside})[0], 403)
        self.assertEqual(private_req("/control/input", dict(pending, csrf=token), headers={"Cookie": inside})[0], 200)
        self.assertEqual(phone.paired, [("native", "123456")])
        self.assertNotIn("123456", str(s.store.audit()))

        # Public HTTP pairing is a separate deployment opt-in.
        import os
        from unittest.mock import patch
        admin = {"DROIDLATCH_DEV_HTTP_ADMIN": "1", "DROIDLATCH_DEV_HTTP_PAIR": "0"}
        with patch.dict(os.environ, admin):
            self.assertEqual(req("/control/input", dict(pending, csrf=csrf), cookie)[0], 403)
            with patch.dict(os.environ, {"DROIDLATCH_DEV_HTTP_PAIR": "1"}):
                self.assertIn(b'data-pair="1"', req("/control?device=native", cookie=cookie)[2])
                self.assertEqual(req("/control/input", pending, cookie)[0], 403)
                self.assertEqual(req("/control/input", dict(pending, csrf=csrf), cookie)[0], 200)
        self.assertEqual(phone.paired, [("native", "123456"), ("native", "123456")])
        self.assertNotIn("123456", str(s.store.audit()))


class NativeTests(unittest.TestCase):
    def test_native_only_header_and_immediate_global_stop(self):
        backend = socketserver.ThreadingTCPServer(("127.0.0.1", 0), NativePhone)
        backend.daemon_threads = True
        backend.response = packet(STLS, 0x01000000, 0, b"")
        fixtures.worker(backend)
        self.addCleanup(backend.server_close)
        self.addCleanup(backend.shutdown)
        target = backend.server_address[1]
        endpoint = NativeEndpoint(NativeConfig("127.0.0.1", 0, "phone", IPv4Network("127.0.0.1/32")), target)
        self.addCleanup(endpoint.close)
        addr = endpoint.socket.getsockname()

        def connect():
            client = socket.create_connection(addr, timeout=2)
            self.addCleanup(client.close)
            return client

        def hello(client):
            client.sendall(packet(CNXN, 0x01000000, 4096, b"host::\0"))

        self.assertTrue(adb_probe(target, "native-tls"))
        self.assertFalse(adb_probe(target, "legacy"))
        with connect() as conn:
            fixtures.AccessTests().disconnected(conn)
        endpoint.set_enabled(True)
        backend.response = packet(AUTH, 1, 0, b"X" * 20)
        with connect() as conn:
            hello(conn)
            fixtures.AccessTests().disconnected(conn)
        backend.response = packet(STLS, 0x01000000, 0, b"")
        with connect() as conn:
            hello(conn)
            self.assertEqual(bytes(read_exact(conn, 24)), backend.response)
            conn.sendall(b"native TLS payload fixture")
            self.assertEqual(bytes(read_exact(conn, 26)), b"native TLS payload fixture")
            endpoint.set_enabled(False)
            fixtures.AccessTests().disconnected(conn)
