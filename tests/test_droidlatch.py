import base64
from dataclasses import replace
import http.client
import json
from pathlib import Path
import socket
import socketserver
import struct
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from urllib.parse import urlencode

from droidlatch.config import BridgeConnection, Config, ControlConfig, Device, PublicADBConfig
from droidlatch.gateway import get_key_lines
from droidlatch.service import Service, password_hash
from droidlatch.store import PolicyError, ssh_key
from droidlatch.web import Handler, Web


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

    def test_configured_device_pause_and_name_survive_restart_keep_same_grant(self):
        self.enable()
        row = self.approve("original visitor", 15)
        old_id = row["id"]
        self.service.mutate("device-rename", {"id": "test", "label": " 原有 <Root> 手机 "})
        self.assertEqual(self.service.devices["test"].label, "原有 <Root> 手机")
        before = self.stream(row["port"])
        self.echo(before)
        unused = self.service.mutate("invite", {"device": "test"})
        self.service.mutate("device-pause", {"id": "test"})
        self.disconnected(before)
        self.denied(row["port"])
        with self.assertRaises(PolicyError):
            self.service.store.apply(unused, "new visitor", key(16))
        with self.assertRaises(PolicyError):
            self.service.mutate("invite", {"device": "test"})
        with self.assertRaises(PolicyError):
            self.service.mutate("device-rotate", {"id": "test"})
        self.service.close()
        self.service = Service(self.service.c)
        self.assertEqual(self.service.devices["test"].label, "原有 <Root> 手机")
        self.assertEqual(self.service.device_status()["test"]["state"], "paused")
        self.denied(row["port"])
        self.service.mutate("device-resume", {"id": "test"})
        self.assertEqual([r["id"] for r in self.service.store.grants("approved")], [old_id])
        self.echo(self.stream(row["port"]))
        self.service.store.apply(unused, "new visitor", key(16))

    def test_fixed_device_link_and_removed_configured_device_survive_restart(self):
        self.enable()
        conf = self.service.c
        target = "test"
        ordinary = self.service.apply({"device": target, "name": "general", "key": key(21)}, "192.0.2.7")
        fixed = self.service.mutate("device-link", {"id": target})["link"]
        self.assertEqual(self.service.mutate("device-link", {"id": target})["link"], fixed)
        with self.assertRaises(PolicyError):
            self.service.apply({"scope": fixed, "device": "different", "name": "wrong target", "key": key(22)}, "")
        member = self.service.apply({"scope": fixed, "name": "scoped", "key": key(22)}, "192.0.2.8")
        rows = {r["name"]: r for r in self.service.store.grants()}
        self.assertEqual((rows["scoped"]["device"], rows["scoped"]["fixed"]), (target, 1))
        self.assertEqual((rows["general"]["source"], rows["general"]["fixed"]), ("192.0.2.7", 0))
        with self.assertRaises(PolicyError):
            self.service.mutate("approved", {"id": str(rows["scoped"]["id"]), "device": "different"})
        self.service.mutate("approved", {"id": str(rows["scoped"]["id"]), "device": target})
        active = self.stream(self.service.store.receipt(member)["port"])
        self.echo(active)
        new = self.service.mutate("device-link-renew", {"id": target})["link"]
        self.assertNotEqual(fixed, new)
        self.assertIsNone(self.service.store.linked_device(fixed))
        self.echo(active)
        with self.assertRaises(PolicyError):
            self.service.mutate("device-remove", {"id": target})
        self.service.mutate("device-pause", {"id": target})
        self.service.mutate("device-remove", {"id": target})
        self.disconnected(active)
        self.service.close()
        self.service = Service(conf)
        self.assertNotIn(target, self.service.devices)
        self.assertIsNone(self.service.store.linked_device(new))
        self.assertEqual(self.service.store.receipt(member)["state"], "revoked")
        self.assertEqual(self.service.store.receipt(ordinary)["state"], "rejected")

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

    def test_device_adb_commands_distinguish_public_and_server_ports(self):
        s = self.service
        renderer = Handler.__new__(Handler)
        renderer.server = SimpleNamespace(s=s, private=True)
        legacy = s.devices["test"]
        native = Device("native", "原生无线测试机", 15800, "native-tls", BridgeConnection("bridge.invalid", 20100, 15801))
        devices = s.devices = {legacy.id: legacy, native.id: native}
        public = PublicADBConfig("127.0.0.1", "gateway.invalid", self.dir / "cert", self.dir / "tls-key",
                                 self.dir / "adb-key", {legacy.id: 17446, native.id: 17447})
        s.c = replace(s.c, public_adb=public, control=ControlConfig(self.dir / "adb", self.dir / "adb-key", 15037))
        def render(enabled, health=None):
            return renderer.device_section("fixture", None, health or {}, devices, enabled)

        legacy_row, native_row = render(True).split('<li data-device="native">')
        self.assertIn('value="adb connect gateway.invalid:17446" data-copy', legacy_row)
        self.assertIn(f'value="adb -H 127.0.0.1 -P 15037 connect 127.0.0.1:{legacy.port}"', legacy_row)
        self.assertNotIn(' pair ', legacy_row)
        self.assertNotIn('17447', legacy_row)
        self.assertIn('value="adb connect gateway.invalid:17447" data-copy', native_row)
        self.assertIn('value="adb -H 127.0.0.1 -P 15037 connect 127.0.0.1:15800"', native_row)
        self.assertIn('value="adb -H 127.0.0.1 -P 15037 pair 127.0.0.1:15801"', native_row)
        self.assertNotIn('17446', native_row)
        self.assertNotIn('value="adb ', render(False))
        paused = {native.id: {"state": "paused", "last_seen": None}}
        self.assertNotIn('value="adb ', render(True, paused).split('<li data-device="native">')[1])
        s.c = replace(s.c, public_adb=None)
        self.assertIn("未配置这台手机的公网原生 ADB 入口", render(True))
        self.assertNotIn('gateway.invalid', render(True))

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
        self.assertIn("网页控制", content)
        self.assertNotIn("网页控制 · 私有入口", content)
        self.assertIn("刷新状态", content)
        self.assertEqual(request("POST", "/device/probe", {"device": "test", "csrf": csrf})[0], 403)
        code, _, reply = request("POST", "/device/probe", {"device": "test", "csrf": csrf}, token)
        self.assertEqual(code, 200)
        self.assertGreater(json.loads(reply)["device"]["checked_at"], 0)
        self.assertEqual(request("POST", "/device/probe", {"device": "unknown", "csrf": csrf}, token)[0], 400)
        self.assertIn("查看配置", content)
        self.assertIn("ADB 连接命令", content)
        self.assertIn(f'127.0.0.1:{self.service.devices["test"].port}', content)
        pause = {"action": "device-pause", "id": "test"}
        self.assertEqual(request("POST", "/action", pause, token)[0], 403)
        self.assertEqual(request("POST", "/action", dict(pause, csrf=csrf), token)[0], 303)
        self.assertIn("恢复远程访问", request("GET", "/", token=token)[2])
        self.assertEqual(json.loads(request("GET", "/live", token=token)[2])["devices"]["test"]["state"], "paused")
        rename = {"action": "device-rename", "id": "test", "csrf": csrf, "label": "<原有手机>"}
        self.assertEqual(request("POST", "/action", rename, token)[0], 303)
        self.assertIn("&lt;原有手机&gt;", request("GET", "/", token=token)[2])
        self.assertEqual(request("POST", "/action", dict(pause, action="device-resume", csrf=csrf), token)[0], 303)
        self.assertEqual(request("POST", "/action", {"action": "intake", "value": "1"}, token)[0], 403)
        self.assertEqual(request("POST", "/action", {"action": "intake", "value": "1", "csrf": csrf},
                                 token, origin_header="http://wrong.invalid")[0], 400)
        self.assertEqual(request("POST", "/action", {"action": "intake", "value": "1", "csrf": csrf}, token)[0], 303)
        join = request("GET", "/join")[2]
        self.assertNotIn("此入口未启用公网原生 ADB", join)
        self.assertNotIn("仅在服务器终端运行", join)
        status, _, content = request("POST", "/action", {"action": "device-link", "id": "test", "csrf": csrf}, token)
        self.assertEqual(status, 200)
        route = re.search(r'(/join\?scope=[A-Za-z0-9_-]+)', content)[1]
        self.assertIn("只申请：", request("GET", route)[2])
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
        store = self.service.store
        original = dict(store.grants("approved")[0])
        alias = {"action": "grant-alias", "id": ident, "alias": "我的笔记本 <A>", "csrf": csrf}
        self.assertEqual(request("POST", "/action", alias)[0], 403)
        self.assertEqual(request("POST", "/action", dict(alias, csrf="invalid"), token)[0], 403)
        self.assertEqual(request("POST", "/action", dict(alias, alias="x" * 61), token)[0], 400)
        self.assertEqual(request("POST", "/action", dict(alias, alias="first" + chr(10) + "second"), token)[0], 400)
        self.assertEqual(request("POST", "/action", dict(alias, id=999), token)[0], 400)
        with self.stream(original["port"]) as stream:
            self.echo(stream)
            status, hdr, _ = request("POST", "/action", alias, token)
            self.assertEqual((status, hdr["Location"]), (303, "/#grants"))
            self.echo(stream)
        dashboard = request("GET", "/", token=token)[2]
        self.assertIn("我的笔记本 &lt;A&gt;", dashboard)
        self.assertIn("&lt;tag&gt; user", dashboard)
        self.assertNotIn("我的笔记本", request("POST", "/receipt", {"receipt": receipt})[2])
        _, _, html = request("GET", "/audit", token=token)
        self.assertIn("编辑访客别名", html)
        reopened = type(store)(store.path, store.start, store.end)
        current = dict(reopened.grants("approved")[0])
        self.assertEqual(current.pop("alias"), alias["alias"])
        original.pop("alias")
        self.assertEqual(current, original)
        self.assertEqual(request("POST", "/action", dict(alias, alias=""), token)[0], 303)
        self.assertNotIn("我的笔记本", request("GET", "/", token=token)[2])
        self.assertEqual(request("POST", "/action", {"action": "logout", "csrf": csrf}, token)[0], 303)
        self.assertEqual(request("GET", "/live", token=token)[0], 401)
