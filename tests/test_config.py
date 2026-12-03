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
