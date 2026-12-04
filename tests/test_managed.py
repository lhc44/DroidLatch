from dataclasses import replace
from html import unescape
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from droidlatch.config import ManagedConfig
from droidlatch.managed import ManagedPhones
from droidlatch.service import Service
from droidlatch.store import PolicyError
from droidlatch.web import Web
from tests import test_droidlatch as fixtures


OPENSSL = os.environ.get("DROIDLATCH_OPENSSL") or shutil.which("openssl")


class Child:
    def __init__(self, argv, **_kwargs):
        self.argv = argv
        self.dead = False

    def poll(self):
        return 0 if self.dead else None

    def terminate(self):
        self.dead = True

    def wait(self, timeout):
        return 0


@unittest.skipUnless(OPENSSL, "OpenSSL for an isolated TLS fixture")
class ManagedPhoneTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.AccessTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.addCleanup(self.fixture.tearDown)
        p = self.fixture.dir
        cfg, crt, key = p / "ca.cnf", p / "ca.crt", p / "ca.key"
        cfg.write_text("[req]\ndistinguished_name=dn\nprompt=no\nx509_extensions=ca\n[dn]\nCN=test-only\n"
                       "[ca]\nbasicConstraints=critical,CA:TRUE\nsubjectAltName=IP:127.0.0.1\n")
        subprocess.run([OPENSSL, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-config", str(cfg), "-keyout", str(key), "-out", str(crt)], check=True, capture_output=True)
        self.cfg = ManagedConfig("127.0.0.1", "127.0.0.1", 20100, 15800, 2, Path(sys.executable), Path(sys.executable),
                                 crt, key, crt)

    def test_unique_profiles_runtime_rotation_pause_and_capacity(self):
        phones = ManagedPhones(self.cfg, self.fixture.dir / "managed", spawn=Child, reserved={"test"})
        self.addCleanup(phones.close)
        a, ap = phones.add("备用手机")
        b, bp = phones.add("工作手机")
        a1, b1 = json.loads(ap), json.loads(bp)
        self.assertNotEqual(a1["token"], b1["token"])
        self.assertNotEqual(a1["secret"], b1["secret"])
        self.assertNotEqual(a1["server_port"], b1["server_port"])
        self.assertEqual(a1["proxy"], a)
        self.assertIn("BEGIN CERTIFICATE", a1["ca_pem"])
        self.assertEqual(phones.inventory()[b].transport, "native-tls")
        phones._sync()
        old = list(phones.procs[a])
        self.assertEqual(phones.existing_profile(a), ap)
        self.assertEqual(phones.existing_profile(b), bp)
        self.assertFalse(any(p.dead for p in old))
        with self.assertRaises(PolicyError):
            phones.existing_profile("not-a-phone")

        for conf in ("frps", "frpc"):
            actual = (phones.root / f"{a}-{conf}.toml").read_text()
            self.assertIn(a1["token"], actual)
            self.assertNotIn(b1["token"], actual)
        self.assertIn('bindAddr="127.0.0.1"', (phones.root / f"{a}-frpc.toml").read_text())
        rotated = json.loads(phones.update(a, "rotate"))
        self.assertNotEqual(a1["token"], rotated["token"])
        self.assertEqual(a1["server_port"], rotated["server_port"])
        self.assertTrue(all(p.dead for p in old))
        self.assertNotIn(a, phones.procs)
        self.assertIn(b, phones.procs)
        with self.assertRaises(PolicyError):
            phones.add("第三部")
        with self.assertRaises(PolicyError):
            phones.update(a, "remove")
        phones.sync_access({a})
        self.assertIn(a, phones.inventory())
        self.assertNotIn(a, phones.procs)
        phones.update(a, "remove")
        new, profile = phones.add("替换手机")
        self.assertNotEqual(a, new)
        self.assertNotEqual(json.loads(profile)["token"], a1["token"])
        self.assertEqual(json.loads(profile)["server_port"], a1["server_port"])
        self.assertFalse(any("token" in row for row in phones.cards()))

    def test_dashboard_copy_only_after_authenticated_post(self):
        self.fixture.service.close()
        with patch("droidlatch.service.ManagedPhones", side_effect=lambda c, root, **kw: ManagedPhones(c, root, spawn=Child, **kw)):
            s = self.fixture.service = Service(replace(self.fixture.service.c, managed=self.cfg))
        web = Web(s)
        fixtures.worker(web)
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        port = web.server_address[1]
        origin = f"http://127.0.0.1:{port}"
        s.c = replace(s.c, origin=origin)

        def req(path, form=None, cookie=None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
            headers = {"Cookie": cookie} if cookie else {}
            if form is not None:
                headers.update({"Origin": origin, "Content-Type": "application/x-www-form-urlencoded"})
            try:
                conn.request("POST" if form is not None else "GET", path, urlencode(form) if form is not None else None, headers)
                reply = conn.getresponse()
                return reply.status, dict(reply.getheaders()), reply.read().decode()
            finally:
                conn.close()

        self.assertEqual(req("/action", {"action": "device-add", "label": "匿名"})[0], 403)
        _, h, _ = req("/login", {"password": "long-test-password-123"})
        cookie = h["Set-Cookie"].split(";", 1)[0]
        _, _, page = req("/", cookie=cookie)
        csrf = re.search(r'name="csrf" value="([^"]+)"', page)[1]
        status, headers, body = req("/action", {"csrf": csrf, "action": "device-add", "label": "备用手机"}, cookie)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(req("/action", {"csrf": csrf, "action": "device-add", "label": "备用手机"}, cookie)[0], 400)
        self.assertEqual(len(s.managed.cards()), 1)
        profile = json.loads(unescape(re.search(r'<label>设备配置 JSON<input value="([^"]+)"', body)[1]))
        self.assertIn(profile["proxy"], s.devices)
        self.assertIn("test", s.devices)
        self.assertNotIn(profile["token"], req("/", cookie=cookie)[2])
        self.assertNotIn(profile["token"], req("/live", cookie=cookie)[2])
        self.assertNotIn(profile["token"], req("/join")[2])
        proxy = profile["proxy"]
        for ident in ("test", proxy):
            _, _, dashboard = req("/", cookie=cookie)
            card = re.search(fr'<li data-device="{ident}">(.*?)</li>', dashboard, re.S)[1]
            self.assertTrue(all(x in card for x in ("查看配置", "保存名称", "暂停远程访问", "最近连通")))
            self.assertEqual("更换连接凭据" in card, ident == proxy)
            data = {"csrf": csrf, "id": ident}
            self.assertEqual(req("/action", dict(data, action="device-rename", label=f"Rename {ident}"), cookie)[0], 303)
            self.assertEqual(req("/action", dict(data, action="device-pause"), cookie)[0], 303)
            self.assertIn(ident, s.devices)
            self.assertIn(f'data-device="{ident}"', req("/", cookie=cookie)[2])
            live = json.loads(req("/live", cookie=cookie)[2])["devices"]
            self.assertEqual(live[ident]["state"], "paused")
            self.assertNotEqual(live[proxy if ident == "test" else "test"]["state"], "paused")
            self.assertEqual(s.devices[ident].label, f"Rename {ident}")
            self.assertEqual(req("/action", dict(data, action="device-resume"), cookie)[0], 303)

    def test_pre_registry_bridge_pause_is_imported_then_uses_shared_policy(self):
        self.fixture.service.close()
        config = replace(self.fixture.service.c, managed=self.cfg)
        # A previously paused provisioned bridge has provider state, but no registry row.
        old_provider = ManagedPhones(self.cfg, config.db.parent / "managed-phones", spawn=Child)
        ident, _ = old_provider.add("Released bridge")
        old_provider.sync_access({ident})
        old_provider.close()
        with patch("droidlatch.service.ManagedPhones", side_effect=lambda c, root, **kw: ManagedPhones(c, root, spawn=Child, **kw)):
            s = self.fixture.service = Service(config)
            self.assertIn(ident, s.devices)
            self.assertEqual(s.device_status()[ident]["state"], "paused")
            s.mutate("device-rename", {"id": ident, "label": "Renamed bridge"})
            s.mutate("device-resume", {"id": ident})
            self.assertTrue(s.managed.cards()[0]["enabled"])
            s.close()
            s = self.fixture.service = Service(config)
        self.assertEqual(s.devices[ident].label, "Renamed bridge")
        self.assertNotIn(ident, s.paused_devices)
        s.mutate("device-pause", {"id": ident})
        self.assertFalse(s.managed.cards()[0]["enabled"])
        s.mutate("device-remove", {"id": ident})
        self.assertNotIn(ident, s.devices)
