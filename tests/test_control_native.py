from dataclasses import replace
import http.client
from ipaddress import IPv4Network
import re
import socket
import socketserver
import unittest
from urllib.parse import urlencode

from droidlatch.config import NativeConfig
from droidlatch.control import input_argv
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

    def set_enabled(self, enabled):
        self.enabled = enabled

    def screen(self, device):
        if not self.enabled:
            raise PolicyError("disabled")
        return b"test image"

    def input(self, device, data):
        if not self.enabled:
            raise PolicyError("disabled")
        self.sent.append((device.id, input_argv(data)))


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
        s.mutate("enabled", {"value": "0"})
        self.assertEqual(req("/control/input", dict(form, csrf=csrf), cookie)[0], 400)
        s.c = replace(s.c, allow_insecure_public_http=True)
        self.assertEqual(req("/control", cookie=cookie)[0], 404)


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
