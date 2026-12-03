import base64
from dataclasses import replace
import http.client
from pathlib import Path
import socket
import socketserver
import struct
import tempfile
import threading
import time
import unittest
from urllib.parse import urlencode

from droidlatch.config import Config, Device
from droidlatch.gateway import get_key_lines
from droidlatch.service import Service, password_hash
from droidlatch.store import PolicyError, ssh_key
from droidlatch.web import Web


def key(seed):
    def field(x):
        return struct.pack(">I", len(x)) + x
    return "ssh-ed25519 " + base64.b64encode(field(b"ssh-ed25519") + field(bytes([seed]) * 32)).decode()


class Echo(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            while data := self.request.recv(256):
                self.request.sendall(data)
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            pass


def worker(server):
    t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    t.start()
    return t


def free_span():
    for first in range(27000, 42000, 10):
        taken = []
        try:
            for port in range(first, first + 7):
                probe = socket.socket()
                taken.append(probe)
                probe.bind(("127.0.0.1", port))
            return first
        except OSError:
            continue
        finally:
            for x in taken:
                x.close()
    raise RuntimeError("No available test port range")


class AccessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="droidlatch-test-")
        self.dir = Path(self.temp.name)
        self.backend = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Echo)
        self.backend.daemon_threads = True
        worker(self.backend)
        self.start = free_span()
        c = Config(self.dir / "state.sqlite", self.dir / "keys.map", 0, self.start, self.start + 6,
                   "http://127.0.0.1", password_hash("long-test-password-123"), "localhost",
                   22, "droidlink", {"test": Device("test", "测试机", self.backend.server_address[1])}, True)
        self.service = Service(c)

    def tearDown(self):
        self.service.close()
        self.backend.shutdown()
        self.backend.server_close()
        self.temp.cleanup()

    def enable(self):
        self.service.mutate("intake", {"value": "1"})
        self.service.mutate("enabled", {"value": "1"})

    def approve(self, name, seed):
        code = self.service.mutate("invite", {"device": "test"})
        receipt = self.service.store.apply(code, name, key(seed))
        item = self.service.store.receipt(receipt)
        self.service.mutate("approved", {"id": str(item["id"])})
        return self.service.store.receipt(receipt)

    def stream(self, port):
        s = socket.create_connection(("127.0.0.1", port), 2)
        self.addCleanup(s.close)
        return s

    def echo(self, stream, payload=b"ping"):
        stream.sendall(payload)
        self.assertEqual(stream.recv(len(payload)), payload)

    def denied(self, port):
        with self.assertRaises(OSError):
            with socket.create_connection(("127.0.0.1", port), 0.25):
                pass

    def disconnected(self, s):
        try:
            self.assertEqual(s.recv(1), b"")
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            pass

    def test_selective_revoke_is_immediate_and_port_never_reassigned(self):
        self.enable()
        a = self.approve("A", 1)
        b = self.approve("B", 2)
        a_tcp, b_tcp = self.stream(a["port"]), self.stream(b["port"])
        self.echo(a_tcp)
        self.echo(b_tcp)
        self.assertIn(f'permitopen="127.0.0.1:{a["port"]}"', get_key_lines(self.service.c.keys, a["fingerprint"])[0])
        self.service.mutate("revoked", {"id": str(a["id"])})
        self.disconnected(a_tcp)
        self.denied(a["port"])
        self.assertEqual([], get_key_lines(self.service.c.keys, a["fingerprint"]))
        self.echo(b_tcp)
        c = self.approve("A again", 1)
        self.assertNotEqual(a["port"], c["port"])
        self.denied(a["port"])
        self.echo(self.stream(c["port"]))

    def test_global_switch_disconnects_and_does_not_delete_grants(self):
        self.enable()
        a = self.approve("A", 3)
        s = self.stream(a["port"])
        self.echo(s)
        self.service.mutate("enabled", {"value": "0"})
        self.disconnected(s)
        self.denied(a["port"])
        self.assertEqual("", self.service.c.keys.read_text())
        self.service.mutate("enabled", {"value": "1"})
        self.echo(self.stream(a["port"]))

    def test_invitation_single_use_and_intake_off_keeps_active(self):
        self.enable()
        a = self.approve("A", 4)
        one = self.service.mutate("invite", {"device": "test"})
        self.service.store.apply(one, "B", key(5))
        with self.assertRaises(PolicyError):
            self.service.store.apply(one, "C", key(6))
        unused = self.service.mutate("invite", {"device": "test"})
        self.service.mutate("intake", {"value": "0"})
        with self.assertRaises(PolicyError):
            self.service.store.apply(unused, "D", key(7))
        self.service.mutate("intake", {"value": "1"})
        with self.assertRaises(PolicyError):
            self.service.store.apply(unused, "D", key(7))
        self.echo(self.stream(a["port"]))

    def test_bind_failure_does_not_issue_access(self):
        self.enable()
        occupier = socket.socket()
        self.addCleanup(occupier.close)
        occupier.bind(("127.0.0.1", self.start))
        occupier.listen()
        a = self.approve("A", 8)
        self.assertIn(a["id"], self.service.gate.snapshot()[1])
        self.assertEqual([], get_key_lines(self.service.c.keys, a["fingerprint"]))

    def test_repeated_requests_cannot_inject_ssh_key_options(self):
        with self.assertRaises(PolicyError):
            ssh_key('command="other" ' + key(9))
        with self.assertRaises(PolicyError):
            ssh_key(key(9) + "\n" + key(10))
        self.assertEqual(ssh_key(key(9))[0], ssh_key(key(9) + " laptop 'quote'")[0])

    def test_authorizations_persist_and_policy_publication_failure_closes_streams(self):
        self.enable()
        a = self.approve("A", 11)
        stream = self.stream(a["port"])
        self.echo(stream)
        # Make atomic replacement fail without changing the system filesystem.
        self.service.c.keys.unlink()
        self.service.c.keys.mkdir()
        with self.assertRaises(PolicyError):
            self.service.mutate("intake", {"value": "0"})
        self.disconnected(stream)
        self.denied(a["port"])
        self.service.c.keys.rmdir()
        self.service.close()
        self.service = Service(self.service.c)
        self.echo(self.stream(a["port"]))

    def test_http_requests_cookies_csrf_and_escaped_output(self):
        web = Web(self.service)
        port = web.server_address[1]
        worker(web)
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        origin = f"http://127.0.0.1:{port}"
        self.service.c = replace(self.service.c, origin=origin)

        def request(method, path, payload=None, token=None, origin_header=origin):
            con = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            headers = {}
            if payload is not None:
                headers = {"Origin": origin_header, "Content-Type": "application/x-www-form-urlencoded"}
            if token:
                headers["Cookie"] = token
            try:
                con.request(method, path, body=urlencode(payload) if payload is not None else None, headers=headers)
                rsp = con.getresponse()
                return rsp.status, dict(rsp.getheaders()), rsp.read().decode()
            finally:
                con.close()

        self.assertEqual(request("GET", "/live")[0], 401)
        status, hdr, _ = request("POST", "/login", {"password": "long-test-password-123"})
        self.assertEqual(status, 303)
        self.assertIn("HttpOnly", hdr["Set-Cookie"])
        token = hdr["Set-Cookie"].split(";", 1)[0]
        import re
        status, hdr, content = request("GET", "/", token=token)
        self.assertEqual(status, 200)
        self.assertIn("frame-ancestors 'none'", hdr["Content-Security-Policy"])
        csrf = re.search(r'name="csrf" value="([^"]+)"', content)[1]
        self.assertEqual(request("POST", "/action", {"action": "intake", "value": "1"}, token)[0], 403)
        self.assertEqual(request("POST", "/action", {"action": "intake", "value": "1", "csrf": csrf},
                                 token, origin_header="http://wrong.invalid")[0], 400)
        self.assertEqual(request("POST", "/action", {"action": "intake", "value": "1", "csrf": csrf}, token)[0], 303)
        _, _, invite_page = request("POST", "/action", {"action": "invite", "device": "test", "csrf": csrf}, token)
        code = re.search(r"/join#([A-Za-z0-9_-]+)", invite_page)[1]
        status, _, receipt_page = request("POST", "/join", {"invite": code, "name": "<tag> user", "key": key(13)})
        self.assertEqual(status, 200)
        receipt = re.search(r"/receipt#([A-Za-z0-9_-]+)", receipt_page)[1]
        self.assertIn("待审批", receipt_page)
        _, _, content = request("GET", "/", token=token)
        self.assertIn("&lt;tag&gt; user", content)
        self.assertNotIn("<tag>", content)
        ident = self.service.store.receipt(receipt)["id"]
        status, _, _ = request("POST", "/action", {"action": "approved", "id": ident, "csrf": csrf}, token)
        self.assertEqual(status, 303)
        _, _, html = request("POST", "/receipt", {"receipt": receipt})
        self.assertIn("长期授权", html)
        self.assertNotIn("adb connect", html)  # The global gate is closed by default.
        status, _, _ = request("POST", "/action", {"action": "enabled", "value": "1", "csrf": csrf}, token)
        self.assertEqual(status, 303)
        self.assertIn("adb connect 127.0.0.1:15555", request("POST", "/receipt", {"receipt": receipt})[2])
        self.assertEqual(request("POST", "/action", {"action": "logout", "csrf": csrf}, token)[0], 303)
        self.assertEqual(request("GET", "/live", token=token)[0], 401)
