"""An opt-in ADB/STLS endpoint which verifies the approved client key before dialing a phone."""
import base64
from datetime import datetime, timedelta, timezone
import logging
import select
import socket
import threading
import time

from .adb_identity import android_key, fingerprint
from .gateway import close_socket
from .probe import AUTH, CNXN, HEADER, STLS, packet
from .relay import read_exact

ADB_TLS_VERSION = 0x01000000
DEADLINE = 5


def greeting(io):
    header = read_exact(io, HEADER.size)
    tag, a, b, size, checksum, magic = HEADER.unpack(header)
    if size > 4096 or magic != tag ^ 0xffffffff:
        raise ValueError("Unexpected ADB handshake packet")
    data = read_exact(io, size)
    if checksum not in {0, sum(data)}:
        raise ValueError("Invalid ADB handshake checksum")
    return (tag, a, b, data), bytes(header + data)


class SecureIO:
    """Bounded OpenSSL operations on a single owning worker thread."""
    def __init__(self, ssl, context, raw, *, server, allowed=None):
        self.ssl = ssl
        self.raw = raw
        self.timeout = DEADLINE
        raw.setblocking(False)
        self.conn = ssl.Connection(context, raw)
        if server:
            self.conn.set_app_data(allowed)
            self.conn.set_accept_state()
        else:
            self.conn.set_connect_state()
        self.call(self.conn.do_handshake)

    def settimeout(self, timeout):
        self.timeout = timeout

    def call(self, op, *args):
        end = time.monotonic() + self.timeout
        while True:
            try:
                return op(*args)
            except self.ssl.WantReadError:
                read, write = [self.raw], []
            except self.ssl.WantWriteError:
                read, write = [], [self.raw]
            left = end - time.monotonic()
            if left <= 0 or not any(select.select(read, write, [], left)[:2]):
                raise TimeoutError()

    def recv(self, count):
        try:
            return self.call(self.conn.recv, count)
        except self.ssl.ZeroReturnError:
            return b""

    def sendall(self, data):
        data = memoryview(data)
        while data:
            count = self.call(self.conn.send, data)
            if count <= 0:
                raise ConnectionError("ADB TLS connection closed")
            data = data[count:]


def copy_stream(left, right, left_raw, right_raw):
    left.settimeout(DEADLINE)
    right.settimeout(DEADLINE)
    forward = {left_raw: (left, right), right_raw: (right, left)}
    while True:
        buffered = [raw for raw, (io, _) in forward.items() if isinstance(io, SecureIO) and io.conn.pending()]
        ready = select.select(list(forward), [], [], 0 if buffered else 1)[0]
        for raw in set(ready + buffered):
            source, target = forward[raw]
            data = source.recv(32768)
            if not data:
                return
            target.sendall(data)


class PublicADB:
    def __init__(self, config, limit, on_request=None):
        from OpenSSL import SSL, crypto
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.x509.oid import NameOID

        self.config, self.ssl, self.crypto = config, SSL, crypto
        self.on_request = on_request
        self.discovery = False
        self.lock, self.slots = threading.RLock(), threading.BoundedSemaphore(limit)
        self.routes, self.listeners, self.streams, self.errors = {}, {}, {}, set()
        self.fronts = {}
        self.gateway_key = serialization.load_pem_private_key(config.adb_key.read_bytes(), password=None)
        self.gateway_public = android_key(self.gateway_key.public_key())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "DroidLatch backend")])
        now = datetime.now(timezone.utc)
        client_cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                       .public_key(self.gateway_key.public_key()).serial_number(x509.random_serial_number())
                       .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=365))
                       .sign(self.gateway_key, hashes.SHA256()))
        self.back = self.context(SSL.TLS_CLIENT_METHOD)
        self.back.use_certificate(client_cert)
        self.back.use_privatekey(self.gateway_key)
        # Android's adbd certificate is not stable across restarts. The phone-side peer
        # is reached only via the operator's authenticated loopback bridge.
        self.front_context(frozenset())

    def front_context(self, fingerprints, discovery=False):
        front = self.context(self.ssl.TLS_SERVER_METHOD)
        try:
            front.use_certificate_chain_file(str(self.config.cert))
            front.use_privatekey_file(str(self.config.key))
            front.check_privatekey()
        except self.ssl.Error as exc:
            raise OSError("Could not load native ADB TLS certificate and key") from exc
        # AOSP clients use these issuer names only as key-selection hints.
        # TLS still proves possession and verify() enforces the per-device allow-list.
        issuers = []
        for fp in sorted(fingerprints):
            name = self.crypto.X509().get_subject()
            name.O = "AdbKey-0"
            name.CN = base64.b64decode(fp.split(":", 1)[1] + "=").hex().upper()
            issuers.append(name)
        if issuers:
            front.set_client_ca_list(issuers)
        front.set_verify(self.ssl.VERIFY_PEER | self.ssl.VERIFY_FAIL_IF_NO_PEER_CERT,
                         self.verify_discovery if discovery else self.verify)
        return front

    def context(self, method):
        ctx = self.ssl.Context(method)
        ctx.set_min_proto_version(self.ssl.TLS1_3_VERSION)
        ctx.set_max_proto_version(self.ssl.TLS1_3_VERSION)
        ctx.set_session_cache_mode(self.ssl.SESS_CACHE_OFF)
        ctx.set_options(self.ssl.OP_NO_TICKET)
        return ctx

    @staticmethod
    def verify(conn, cert, _error, depth, _verified):
        return depth == 0 and fingerprint(cert.to_cryptography().public_key()) in conn.get_app_data()

    @staticmethod
    def verify_discovery(_conn, cert, _error, depth, _verified):
        from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
        key = cert.to_cryptography().public_key()
        # A self-signed certificate is a public-key carrier only. do_handshake()
        # must still prove possession, and the route lookup alone grants access.
        return (depth == 0 and isinstance(key, RSAPublicKey) and key.key_size == 2048
                and key.public_numbers().e in (3, 65537))

    def replace(self, ports, devices, grants, *, discovery=False):
        with self.lock:
            discovery = bool(discovery and self.on_request)
            mapped = {ident: {} for ident in ports}
            for entry in grants:
                ident = entry["device"]
                if ident in mapped:
                    dev = devices[ident]
                    mapped[ident][entry["fingerprint"]] = (entry["id"], dev.port, dev.transport)
            fronts = {}
            for ident, routes in mapped.items():
                if routes or discovery:
                    allowed = frozenset(routes)
                    previous = self.fronts.get(ident)
                    if previous and previous[:2] == (allowed, discovery):
                        fronts[ident] = previous
                    else:
                        fronts[ident] = (allowed, discovery, self.front_context(allowed, discovery))
            self.fronts = fronts
            self.routes = mapped
            self.discovery = discovery
            for sock, (ident, fp, route, upstream) in list(self.streams.items()):
                if self.routes.get(ident, {}).get(fp) != route:
                    close_socket(sock)
                    close_socket(upstream)
            for ident, (port, listener) in list(self.listeners.items()):
                if ports.get(ident) != port:
                    del self.listeners[ident]
                    close_socket(listener)
            self.errors = set()
            for ident, port in ports.items():
                if ident in self.listeners:
                    continue
                try:
                    listener = socket.create_server((self.config.bind, port), backlog=16)
                except OSError:
                    self.errors.add(ident)
                    continue
                listener.settimeout(.5)
                self.listeners[ident] = (port, listener)
                threading.Thread(target=self.accept, args=(ident, listener), daemon=True).start()

    def accept(self, ident, listener):
        while True:
            try:
                client, peer = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with self.lock:
                if (self.listeners.get(ident, (None, None))[1] is not listener
                        or ident not in self.fronts or not self.slots.acquire(False)):
                    close_socket(client)
                    continue
            threading.Thread(target=self.handle, args=(ident, client, peer[0]), daemon=True).start()

    def backend(self, upstream, transport, hello):
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding, utils
        upstream.sendall(hello)
        response, wire = greeting(upstream)
        if transport == "native-tls":
            if response != (STLS, ADB_TLS_VERSION, 0, b""):
                raise ValueError("Expected Android wireless debugging")
            upstream.sendall(packet(STLS, ADB_TLS_VERSION, 0, b""))
            server = SecureIO(self.ssl, self.back, upstream, server=False)
            response, wire = greeting(server)
        else:
            server = upstream
            if response[0:3] != (AUTH, 1, 0) or len(response[3]) != 20:
                raise ValueError("Expected an authenticated private ADB backend")
            signature = self.gateway_key.sign(response[3], padding.PKCS1v15(), utils.Prehashed(hashes.SHA1()))
            upstream.sendall(packet(AUTH, 2, 0, signature))
            response, wire = greeting(upstream)
        if response[0] != CNXN or not response[3].startswith(b"device::"):
            raise ValueError("Android has not authorized the gateway ADB key")
        return server, wire

    def handle(self, ident, client, source):
        upstream = None
        stage = "ADB upgrade"
        try:
            with self.lock:
                context = self.fronts.get(ident)
            if not context:
                return
            allowed, supports_discovery, tls = context
            handshake, hello = greeting(client)
            if handshake[0] != CNXN or not handshake[3].startswith(b"host::"):
                return
            client.sendall(packet(STLS, ADB_TLS_VERSION, 0, b""))
            if greeting(client)[0] != (STLS, ADB_TLS_VERSION, 0, b""):
                return
            stage = "client authentication"
            front = SecureIO(self.ssl, tls, client, server=True, allowed=allowed)
            key = front.conn.get_peer_certificate().to_cryptography().public_key()
            fp = fingerprint(key)
            with self.lock:
                route = self.routes.get(ident, {}).get(fp)
                if route:
                    upstream = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    self.streams[client] = (ident, fp, route, upstream)
                may_request = not route and supports_discovery and self.discovery and ident in self.fronts
            if not route:
                if may_request:
                    self.on_request(ident, android_key(key), fp, source)
                return
            upstream.settimeout(DEADLINE)
            stage = "phone authentication"
            upstream.connect(("127.0.0.1", route[1]))
            target, response = self.backend(upstream, route[2], hello)
            front.sendall(response)
            stage = "active session"
            copy_stream(front, target, client, upstream)
        except (OSError, ValueError, self.ssl.Error) as error:
            logging.debug("Native ADB %s: %s stopped (%s)", ident, stage, error)
        finally:
            if upstream is not None:
                close_socket(upstream)
            close_socket(client)
            with self.lock:
                self.streams.pop(client, None)
            self.slots.release()

    def snapshot(self):
        with self.lock:
            counts = {str(route[0]): 0 for ident, grants in self.routes.items() if ident not in self.errors
                      for route in grants.values()}
            for _, _, route, _ in self.streams.values():
                if str(route[0]) in counts:
                    counts[str(route[0])] += 1
            return counts, {route[0] for ident in self.errors for route in self.routes.get(ident, {}).values()}

    def close(self):
        self.replace({}, {}, [])
