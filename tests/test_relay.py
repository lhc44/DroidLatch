from contextlib import redirect_stdout
from io import StringIO
from types import SimpleNamespace
import json
from dataclasses import replace
import http.client
from pathlib import Path
import os
import re
import shutil
import socket
import socketserver
import ssl
import subprocess
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from droidlatch.certcli import execute, load_receipt, request as request_receipt, visitor_origin
from droidlatch.config import Device, RelayConfig
from droidlatch.relay import client_connect, client_context
from droidlatch.service import Service
from droidlatch.web import Web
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
        second = socketserver.ThreadingTCPServer(("127.0.0.1", 0), fixtures.Echo)
        second.daemon_threads = True
        fixtures.worker(second)
        self.addCleanup(second.server_close)
        self.addCleanup(second.shutdown)
        devices = {**old.service.c.devices, "other": Device("other", "Other phone", second.server_address[1])}
        old.service = service = Service(replace(old.service.c, devices=devices, self_service_device="test",
                                                relay=RelayConfig("127.0.0.1", "127.0.0.1", 0, cert_server, key_server)))
        relay_port = service.relay.socket.getsockname()[1]
        web = Web(service)
        fixtures.worker(web)
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        local_origin = f"http://127.0.0.1:{web.server_address[1]}"
        service.c = replace(service.c, origin=local_origin, relay=replace(service.c.relay, port=relay_port))

        def public_apply(name, cert_path, extra=None):
            payload = {"name": name, "key": cert_path.read_text(), "device": "test", **(extra or {})}
            conn = http.client.HTTPConnection(*web.server_address, timeout=3)
            try:
                conn.request("POST", "/join", urlencode(payload),
                             {"Content-Type": "application/x-www-form-urlencoded", "Origin": local_origin})
                response = conn.getresponse()
                return response.status, response.read().decode()
            finally:
                conn.close()

        def invite(name, cert_path, approve=True, device="test"):
            code = service.mutate("invite", {"device": device})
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

        self.assertEqual(public_apply("A", a)[0], 400)
        service.mutate("intake", {"value": "1"})
        self.assertEqual(public_apply("A", a, {"invite": "bad"})[0], 400)
        self.assertEqual(public_apply("A", a, {"device": ""})[0], 400)
        self.assertEqual(public_apply("A", a, {"device": "not-configured"})[0], 400)
        status, form = public_apply("A", a)
        self.assertEqual(status, 200)
        receipt = re.search(r"/receipt#([A-Za-z0-9_-]+)", form)[1]
        request = service.store.receipt(receipt)
        self.assertEqual((request["device"], request["state"], request["port"]), ("test", "pending", None))
        self.assertEqual(public_apply("Duplicate", a)[0], 400)
        with patch("droidlatch.store.SELF_SERVICE_PENDING_LIMIT", 1):
            self.assertIn("队列已满", public_apply("B", b)[1])
        ia = request["id"]
        denied(context_a, ia)  # pending requests never receive a working relay
        service.mutate("approved", {"id": str(ia)})
        ib, ic = invite("B", b, device="other"), invite("C", c, False)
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
            service.mutate("device-pause", {"id": "test"})
            old.disconnected(one)
            denied(context_a, ia)
            old.echo(two, b"unpaused phone unaffected")
            self.assertIn("已暂停远程访问", public_apply("C", c)[1])
            service.mutate("device-resume", {"id": "test"})
            with connect(context_a, ia) as resumed:
                old.echo(resumed, b"same certificate and grant works")
                service.mutate("revoked", {"id": str(ia)})
                old.disconnected(resumed)
            denied(context_a, ia)
            old.echo(two, b"B still works")
            service.mutate("enabled", {"value": "0"})
            old.disconnected(two)
            denied(context_b, ib)
        service.mutate("enabled", {"value": "1"})
        with connect(context_b, ib) as two:
            old.echo(two, b"B reconnected")

        cert_cli, cli_key = cert("visitor-cli", "clientAuth")
        code = service.mutate("invite", {"device": "other"})
        args = SimpleNamespace(mode="cert-apply", join=local_origin + "/join#" + code,
                               name="CLI test", cert=cert_cli, key=cli_key, ca=cert_server,
                               device=None, allow_http=False, local_port=15555, receipt_file=base / "receipt.json")
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(execute(args), 0)
        self.assertEqual(json.loads(output.getvalue()), {"status": "pending", "ready": False})
        origin, token = load_receipt(args.receipt_file, False)
        self.assertEqual(origin, local_origin)
        self.assertNotIn(token, output.getvalue())
        args.mode = "cert-connect"
        with patch("droidlatch.certcli.run_client") as relay, redirect_stdout(StringIO()):
            self.assertEqual(execute(args), 2)
            relay.assert_not_called()
        grant = service.store.receipt(token)["id"]
        service.mutate("approved", {"id": str(grant)})
        args.mode = "cert-status"
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(execute(args), 0)
        self.assertEqual(json.loads(output.getvalue()), {"status": "approved", "ready": True})
        args.mode = "cert-connect"
        with patch("droidlatch.certcli.run_client") as relay, redirect_stdout(StringIO()):
            self.assertEqual(execute(args), 0)
            relay.assert_called_once_with("127.0.0.1", relay_port, grant, 15555, cert_cli, cli_key, cert_server)
        service.mutate("revoked", {"id": str(grant)})
        self.assertEqual(request_receipt(origin, "/receipt", {"receipt": token}).state, "revoked")
        with self.assertRaises(ValueError):
            visitor_origin("http://example.test/join", False)
