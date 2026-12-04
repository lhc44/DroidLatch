from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import urlopen
from zipfile import ZipFile

from droidlatch.ai_prompts import certificate_for
from droidlatch.cli_bundle import Bundle, archive, build, public_ca
from droidlatch.web import Web


class HostedCliTests(unittest.TestCase):
    def test_reject_private_pem(self):
        with self.assertRaises(ValueError):
            public_ca(b"-----BEGIN PRIVATE KEY-----\nAA==\n-----END PRIVATE KEY-----\n")

    def test_bundle_download_and_offline_commands(self):
        try:
            from cryptography import x509
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
            from cryptography.x509.oid import NameOID
        except ImportError:
            self.skipTest("cryptography is needed to generate an isolated public CA fixture")
        key = Ed25519PrivateKey.generate()
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test-only CLI package CA")])
        now = datetime.now(timezone.utc)
        ca = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
              .public_key(key.public_key()).serial_number(1)
              .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
              .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
              .sign(key, algorithm=None).public_bytes(serialization.Encoding.PEM))
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            root = Path(__file__).resolve().parents[1]
            data = build(root, ca)
            self.assertEqual(data, build(root, ca))
            path = tmp / "client.zip"
            path.write_bytes(data)
            bundle = Bundle(path)
            with ZipFile(path) as z:
                self.assertEqual(set(z.namelist()), {"droidlatch-cli.pyz", "server-ca.crt", "README.txt"})
                app = tmp / "droidlatch-cli.pyz"
                app.write_bytes(z.read(app.name))
            for mode in ("cert-apply", "cert-status", "cert-connect"):
                run = subprocess.run([sys.executable, "-I", "-S", "-X", "utf8", str(app), mode, "--help"],
                                     cwd=tmp, check=True, capture_output=True)
                self.assertIn(mode.encode(), run.stdout)
            bad = tmp / "extra.zip"
            bad.write_bytes(archive({"secret.txt": b"accidental extra file"}))
            with self.assertRaises(ValueError):
                Bundle(bad)
            join = "http://example.test:8781/join?scope=fixture"
            prompt = certificate_for(join, bundle=bundle, public_http=True)
            self.assertIn(join, prompt)
            self.assertIn("http://example.test:8781" + bundle.path, prompt)
            self.assertIn(hashlib.sha256(data).hexdigest(), prompt)
            self.assertNotIn('--device "<设备 ID>"', prompt)
            self.assertIn('--device "<设备 ID>"', certificate_for("https://example.test/join", bundle=bundle))
            svc = SimpleNamespace(c=SimpleNamespace(port=0))
            with patch.dict(os.environ, {"DROIDLATCH_CLI_BUNDLE": str(path)}), Web(svc) as site:
                thread = threading.Thread(target=site.serve_forever, daemon=True)
                thread.start()
                try:
                    url = f"http://127.0.0.1:{site.server_port}"
                    with urlopen(url + bundle.path, timeout=5) as res:
                        self.assertEqual(res.headers.get_content_type(), "application/zip")
                        self.assertEqual(res.read(), data)
                    with self.assertRaises(HTTPError) as err:
                        urlopen(url + "/downloads/other.zip", timeout=5)
                    self.assertEqual(err.exception.code, 404)
                    err.exception.close()
                finally:
                    site.shutdown()
                    thread.join(5)
