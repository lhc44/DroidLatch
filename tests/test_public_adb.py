import importlib.util
import os
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import socket
import socketserver
import ssl
import subprocess
import time
import unittest
from unittest.mock import patch

from droidlatch.config import Device, PublicADBConfig
from droidlatch.probe import AUTH, CNXN, STLS, packet
from droidlatch.public_adb import ADB_TLS_VERSION, SecureIO, greeting
from droidlatch.relay import read_exact
from droidlatch.service import Service
from tests import test_droidlatch as fixtures


def free_port():
    with socket.create_server(("127.0.0.1", 0)) as listener:
        return listener.getsockname()[1]


class Phone(socketserver.BaseRequestHandler):
    def handle(self):
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding, utils
        token = b"t" * 20
        try:
            self.request.settimeout(2)
            if greeting(self.request)[0][0] != CNXN:
                return
            self.request.sendall(packet(AUTH, 1, 0, token))
            response, _ = greeting(self.request)
            if response[:3] != (AUTH, 2, 0):
                return
            self.server.gateway_key.verify(response[3], token, padding.PKCS1v15(), utils.Prehashed(hashes.SHA1()))
            self.request.sendall(packet(CNXN, 0x01000001, 4096, b"device::ro.product.model=fixture\0"))
            while data := self.request.recv(64):
                self.request.sendall(data)
        except (OSError, ValueError):
            return


class WirelessPhone(socketserver.BaseRequestHandler):
    def handle(self):
        from OpenSSL import SSL
        try:
            if greeting(self.request)[0][0] != CNXN:
                return
            self.request.sendall(packet(STLS, ADB_TLS_VERSION, 0, b""))
            if greeting(self.request)[0] != (STLS, ADB_TLS_VERSION, 0, b""):
                return
            peer = SecureIO(SSL, self.server.tls, self.request, server=True, allowed=self.server.allowed)
            peer.sendall(packet(CNXN, 0x01000001, 4096, b"device::ro.product.model=wireless\0"))
            while data := peer.recv(64):
                peer.sendall(data)
        except (OSError, ValueError, SSL.Error):
            return


@unittest.skipUnless(importlib.util.find_spec("OpenSSL"), "install optional public-adb dependencies")
class PublicADBTests(unittest.TestCase):
    def setUp(self):
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
        self.fixture = fixtures.AccessTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.addCleanup(self.fixture.tearDown)
        self.fixture.service.close()

        def cert(label):
            k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            dn = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, label)])
            now = datetime.now(timezone.utc)
            crt = (x509.CertificateBuilder().subject_name(dn).issuer_name(dn).public_key(k.public_key())
                   .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
                   .serial_number(x509.random_serial_number()).sign(k, hashes.SHA256()))
            cpath, kpath = self.fixture.dir / (label + ".crt"), self.fixture.dir / (label + ".pem")
            cpath.write_bytes(crt.public_bytes(serialization.Encoding.PEM))
            kpath.write_bytes(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                             serialization.NoEncryption()))
            return k, cpath, kpath

        self.cert_factory = cert
        gateway, self.ca, gateway_key = cert("localhost")
        from OpenSSL import SSL
        from droidlatch.adb_identity import fingerprint
        phones, ports, devices = {}, {}, {}
        for ident in ("alpha", "beta"):
            wireless = ident == "beta"
            phones[ident] = backend = socketserver.ThreadingTCPServer(("127.0.0.1", 0), WirelessPhone if wireless else Phone)
            backend.daemon_threads = True
            backend.gateway_key = gateway.public_key()
            fixtures.worker(backend)
            self.addCleanup(backend.server_close)
            self.addCleanup(backend.shutdown)
            ports[ident] = free_port()
            devices[ident] = Device(ident, ident, backend.server_address[1], "native-tls" if wireless else "legacy")
            if wireless:
                backend.tls = ctx = SSL.Context(SSL.TLS_SERVER_METHOD)
                ctx.set_min_proto_version(SSL.TLS1_3_VERSION)
                ctx.use_certificate_file(str(self.ca))
                ctx.use_privatekey_file(str(gateway_key))
                backend.allowed = {fingerprint(gateway.public_key())}
                ctx.set_verify(SSL.VERIFY_PEER | SSL.VERIFY_FAIL_IF_NO_PEER_CERT, lambda conn, crt, err, depth, ok:
                               depth == 0 and fingerprint(crt.to_cryptography().public_key()) in conn.get_app_data())
        self.ports = ports
        config = PublicADBConfig("127.0.0.1", "localhost", self.ca, gateway_key, gateway_key, ports)
        self.service = self.fixture.service = Service(replace(self.fixture.service.c, devices=devices, public_adb=config))
        self.fixture.enable()

    def ask(self, device, key, name):
        from droidlatch.adb_identity import android_key
        token = self.service.apply({"device": device, "key": android_key(key.public_key()) + " visitor@pc",
                                    "name": name, "method": "native"}, "192.0.2.1")
        return self.service.store.receipt(token)

    def dial(self, ident, cert):
        ctx = ssl.create_default_context(cafile=str(self.ca))
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        if cert:
            ctx.load_cert_chain(*cert)
        with socket.create_connection(("127.0.0.1", self.ports[ident]), 3) as raw:
            raw.sendall(packet(CNXN, 0x01000001, 4096, b"host::features=\0"))
            self.assertEqual(greeting(raw)[0], (STLS, ADB_TLS_VERSION, 0, b""))
            raw.sendall(packet(STLS, ADB_TLS_VERSION, 0, b""))
            front = ctx.wrap_socket(raw, server_hostname="localhost")
            try:
                front.settimeout(2)
                self.assertEqual(greeting(front)[0][0], CNXN)
            except BaseException:
                front.close()
                raise
            self.addCleanup(front.close)
            return front

    def test_identity_is_scoped_and_revocation_closes_only_matching_session(self):
        one, a, ap = self.cert_factory("visitor-a")
        two, b, bp = self.cert_factory("visitor-b")
        ra, rb = self.ask("alpha", one, "A"), self.ask("alpha", two, "B")
        other = self.ask("beta", two, "B on beta")
        for grant in (ra, rb, other):
            self.service.mutate("approved", {"id": str(grant["id"])})
        with self.assertRaises(OSError):
            self.dial("alpha", None)
        with self.assertRaises(OSError):
            self.dial("beta", (a, ap))
        x, y = self.dial("alpha", (a, ap)), self.dial("alpha", (b, bp))
        self.fixture.echo(x)
        self.fixture.echo(y)
        self.service.mutate("revoked", {"id": str(ra["id"])})
        self.assertEqual(x.recv(1), b"")
        self.fixture.echo(y)
        with self.assertRaises(OSError):
            self.dial("alpha", (a, ap))
        self.service.mutate("device-pause", {"id": "alpha"})
        self.assertEqual(y.recv(1), b"")
        self.fixture.echo(self.dial("beta", (b, bp)))

    def test_first_connect_requests_only_after_tls_no_backend_before_approval(self):
        from droidlatch.adb_identity import fingerprint
        from droidlatch.store import PolicyError
        one, cert, key = self.cert_factory("discovery-client")
        backend = self.service.public_adb.backend
        with patch.object(self.service.public_adb, "backend", wraps=backend) as probe:
            for _ in range(2):
                with self.assertRaises(OSError):
                    self.dial("alpha", (cert, key))
            probe.assert_not_called()
        req, = self.service.store.grants("pending")
        self.assertEqual((req["device"], req["fingerprint"], req["fixed"], req["source"], req["discovered"]),
                         ("alpha", fingerprint(one.public_key()), 1, "127.0.0.1", 1))
        with self.assertRaises(PolicyError):
            self.service.mutate("approved", {"id": str(req["id"]), "device": "beta"})
        self.service.mutate("approved", {"id": str(req["id"])})
        existing = self.dial("alpha", (cert, key))
        self.service.mutate("intake", {"value": "0"})
        self.fixture.echo(existing)
        with self.assertRaises(OSError):
            self.dial("beta", (cert, key))
        self.assertFalse(self.service.store.grants("pending"))
        self.service.mutate("revoked", {"id": str(req["id"])})
        self.assertEqual(existing.recv(1), b"")
        with self.assertRaises(OSError):
            self.dial("alpha", (cert, key))
        self.assertFalse(self.service.store.grants("pending"))
        self.service.mutate("intake", {"value": "1"})
        with patch.object(self.service.public_adb, "backend", wraps=backend) as probe:
            for _ in range(2):
                with self.assertRaises(OSError):
                    self.dial("alpha", (cert, key))
            probe.assert_not_called()
        again, = self.service.store.grants("pending")
        self.assertNotEqual(again["id"], req["id"])
        self.assertEqual(again["fingerprint"], req["fingerprint"])
        with self.assertRaises(PolicyError):
            self.service.mutate("approved", {"id": str(req["id"])})
        self.service.mutate("approved", {"id": str(again["id"])})
        self.fixture.echo(self.dial("alpha", (cert, key)))

    def test_expired_pending_id_cannot_approve_new_attempt_from_same_key(self):
        from droidlatch.store import NATIVE_DISCOVERY_LIFETIME, PolicyError
        _, cert, key = self.cert_factory("expired-client")
        now = time.time()
        with self.assertRaises(OSError):
            self.dial("alpha", (cert, key))
        before, = self.service.store.grants("pending")
        with patch("droidlatch.store.time.time", return_value=now + NATIVE_DISCOVERY_LIFETIME + 1):
            self.assertFalse(self.service.store.grants("pending"))
            with self.assertRaises(PolicyError):
                self.service.mutate("approved", {"id": str(before["id"])})
            with self.assertRaises(OSError):
                self.dial("alpha", (cert, key))
            after, = self.service.store.grants("pending")
            self.assertNotEqual(before["id"], after["id"])

    @unittest.skipUnless(os.environ.get("DROIDLATCH_TEST_ADB"), "official adb binary not configured")
    def test_official_adb_connect_requests_then_uses_the_same_port_when_approved(self):
        from droidlatch.adb_identity import android_key
        visitor, _, pem = self.cert_factory("official-client")
        folder = self.fixture.dir / "adb-home"
        folder.mkdir()
        android = folder / ".android"
        android.mkdir()
        key = android / "adbkey"
        key.write_bytes(pem.read_bytes())
        (android / "adbkey.pub").write_text(android_key(visitor.public_key()), encoding="ascii")
        adb = os.environ["DROIDLATCH_TEST_ADB"]
        client = [adb, "-P", str(free_port())]
        env = dict(os.environ, ANDROID_USER_HOME=str(android), ANDROID_SDK_HOME=str(folder), HOME=str(folder),
                   USERPROFILE=str(folder), ADB_VENDOR_KEYS=str(key))
        env.pop("ADB_SERVER_SOCKET", None)

        def run(*args):
            return subprocess.run([*client, *args], env=env, text=True, capture_output=True, timeout=15, check=True)

        self.addCleanup(run, "kill-server")
        address = f"127.0.0.1:{self.ports['alpha']}"
        run("connect", address)
        self.assertNotIn(address + "\tdevice", run("devices").stdout)
        grant, = self.service.store.grants("pending")
        self.assertEqual(grant["discovered"], 1)
        self.service.mutate("approved", {"id": str(grant["id"])})
        result = run("connect", address)
        self.assertIn(address + "\tdevice", run("devices").stdout, result.stdout + result.stderr)
        self.service.mutate("revoked", {"id": str(grant["id"])})
        for _ in range(20):
            if address + "\tdevice" not in run("devices").stdout:
                break
            time.sleep(.1)
        else:
            self.fail("Official client remained connected after revocation")
