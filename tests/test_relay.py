from dataclasses import replace
from pathlib import Path
import os
import shutil
import socket
import ssl
import subprocess
import unittest

from droidlatch.config import RelayConfig
from droidlatch.relay import client_connect, client_context
from droidlatch.service import Service
from tests import test_droidlatch as fixtures


OPENSSL = os.environ.get("DROIDLATCH_OPENSSL") or shutil.which("openssl")


@unittest.skipUnless(OPENSSL, "OpenSSL command for certificate fixtures")
class RelayTests(unittest.TestCase):
    def test_fixed_tls_port_approved_certificates_revoke_and_reject_plain_adb(self):
        # Reuse the isolated loopback fixture, not any real ADB target.
        old = fixtures.AccessTests()
        old.setUp()
        self.addCleanup(old.doCleanups)
        self.addCleanup(old.tearDown)
        old.service.close()
        base = old.dir

        def cert(name, usage, san=None):
            crt, key = base / f"{name}.crt", base / f"{name}.key"
            cmd = [OPENSSL, "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                   "-days", "1", "-subj", f"/CN={name}", "-addext", f"extendedKeyUsage={usage}",
                   "-out", str(crt), "-keyout", str(key)]
            if san:
                cmd += ["-addext", f"subjectAltName={san}"]
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            return crt, key

        cert_server, key_server = cert("relay", "serverAuth", "IP:127.0.0.1")
        def client(name):
            crt, key = cert(name, "clientAuth")
            return crt, client_context(cert_server, crt, key)

        a, context_a = client("visitor-a")
        b, context_b = client("visitor-b")
        c, context_c = client("visitor-c")
        old.service = service = Service(replace(old.service.c, relay=RelayConfig("127.0.0.1", "127.0.0.1", 0,
                                                                                cert_server, key_server)))
        relay_port = service.relay.socket.getsockname()[1]

        def invite(name, cert_path, approve=True):
            code = service.mutate("invite", {"device": "test"})
            secret = service.store.apply(code, name, Path(cert_path).read_text(), tls=True)
            ident = service.store.receipt(secret)["id"]
            if approve:
                service.mutate("approved", {"id": str(ident)})
            return ident

        def connect(context, ident):
            return client_connect(context, "127.0.0.1", relay_port, ident)

        def denied(context, ident):
            with self.assertRaises(OSError):
                with connect(context, ident):
                    pass

        service.mutate("intake", {"value": "1"})
        ia, ib, ic = invite("A", a), invite("B", b), invite("C", c, False)
        denied(context_a, ia)  # closed by default
        service.mutate("enabled", {"value": "1"})
        for context, ident in [(context_c, ic), (context_c, ia), (context_a, ib),
                               (ssl.create_default_context(cafile=str(cert_server)), ia)]:
            denied(context, ident)
        with socket.create_connection(("127.0.0.1", relay_port), 2) as raw:
            try:
                raw.sendall(b"CNXN" * 8)
                self.assertNotEqual(raw.recv(8), b"CNXNCNXN")
            except (ConnectionResetError, ConnectionAbortedError):
                pass
        with connect(context_a, ia) as one, connect(context_b, ib) as two:
            old.echo(one, b"stream A")
            old.echo(two, b"stream B")
            service.mutate("revoked", {"id": str(ia)})
            old.disconnected(one)
            denied(context_a, ia)
            old.echo(two, b"B still works")
            service.mutate("enabled", {"value": "0"})
            old.disconnected(two)
            denied(context_b, ib)
        service.mutate("enabled", {"value": "1"})
        with connect(context_b, ib) as two:
            old.echo(two, b"B reconnected")
