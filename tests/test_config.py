import json
from pathlib import Path
import tempfile
import unittest

from droidlatch.config import Config


class PublicWebConfigTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.conf = Path(temp.name) / "config.json"
        example = Path(__file__).resolve().parents[1] / "deploy" / "config.tls.example.json"
        self.sample = json.loads(example.read_text(encoding="utf-8"))
        self.sample["admin_password_hash"] = "scrypt$" + "0" * 32 + "$" + "0" * 64

    def load(self, **settings):
        self.conf.write_text(json.dumps({**self.sample, **settings}), encoding="utf-8")
        return Config.load(self.conf)

    def test_http_needs_explicit_matching_mode(self):
        self.assertTrue(self.load().insecure_local)
        for settings in (
            {"public_origin": "http://192.0.2.1"},
            {"public_origin": "http://192.0.2.1", "insecure_local": False},
            {"public_origin": "http://192.0.2.1", "allow_insecure_public_http": True},
            {"public_origin": "https://192.0.2.1", "insecure_local": False, "allow_insecure_public_http": True},
        ):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                self.load(**settings)
        cfg = self.load(public_origin="http://192.0.2.1", insecure_local=False, allow_insecure_public_http=True,
                        self_service_device="test-phone")
        self.assertTrue(cfg.allow_insecure_public_http)
        self.assertEqual(cfg.self_service_device, "test-phone")
        self.assertFalse(self.load(public_origin="https://192.0.2.1", insecure_local=False).allow_insecure_public_http)

    def test_self_service_requires_a_configured_tls_target(self):
        with self.assertRaises(ValueError):
            self.load(self_service_device="missing")
        with self.assertRaises(ValueError):
            self.load(self_service_device="test-phone", tls_relay=None, ssh_host="example.net")

    def test_devices_can_be_configured_only_bridge_only_or_both(self):
        bridge = dict(host="127.0.0.1", frps="frps", frpc="frpc", cert="cert", key="key", ca="ca")
        self.assertIsNone(self.load().managed)
        self.assertTrue(self.load(managed_devices=bridge).devices)
        self.assertFalse(self.load(devices=[], managed_devices=bridge, self_service_device=None).devices)
        with self.assertRaisesRegex(ValueError, "loopback visitor or enable managed bridges"):
            self.load(devices=[], self_service_device=None)

    def test_control_and_native_require_private_configuration(self):
        with self.assertRaisesRegex(ValueError, "Phone control requires HTTPS"):
            self.load(public_origin="http://192.0.2.1", insecure_local=False, allow_insecure_public_http=True,
                      phone_control={"adb": "adb", "adb_key": "key"})
        with self.assertRaisesRegex(ValueError, "Native ADB must bind"):
            self.load(native_adb={"bind": "0.0.0.0", "source_subnet": "0.0.0.0/0", "port": 17445, "device": "test-phone"})
        with self.assertRaisesRegex(ValueError, "TLS-only backend"):
            self.load(native_adb={"bind": "127.0.0.1", "source_subnet": "127.0.0.1/32", "port": 17445, "device": "test-phone"})

    def test_opt_in_public_adb_uses_distinct_ports_and_private_admin_under_http(self):
        opts = dict(host="gateway.example.test", cert="tls.crt", key="tls.key", adb_key="adbkey", ports={"test-phone": 17446})
        http = dict(public_origin="http://192.0.2.1:8781", insecure_local=False, allow_insecure_public_http=True)
        with self.assertRaisesRegex(ValueError, "separate private admin"):
            self.load(public_adb=opts, **http)
        cfg = self.load(public_adb=opts, phone_control={"adb": "adb", "adb_key": "key", "private_web_port": 8782}, **http)
        self.assertEqual(cfg.public_adb.ports, {"test-phone": 17446})
        self.assertEqual(cfg.control.private_web_port, 8782)
        with self.assertRaisesRegex(ValueError, "distinct from all"):
            self.load(public_adb=dict(opts, ports={"test-phone": 7443}))

    def test_public_http_phone_controls_require_a_separate_boolean_opt_in(self):
        http = dict(public_origin="http://192.0.2.1:8781", insecure_local=False, allow_insecure_public_http=True)
        control = {"adb": "adb", "adb_key": "key"}
        with self.assertRaisesRegex(ValueError, "Phone control requires"):
            self.load(phone_control=control, **http)
        cfg = self.load(phone_control=dict(control, allow_public_http=True), **http)
        self.assertTrue(cfg.control.allow_public_http)
        for value in ("true", 1):
            with self.assertRaisesRegex(ValueError, "Public HTTP control opt-in"):
                self.load(phone_control=dict(control, allow_public_http=value), **http)
        with self.assertRaisesRegex(ValueError, "Public HTTP control opt-in"):
            self.load(phone_control=dict(control, allow_public_http=True))
