"""Fixed-port mTLS transport. The existing per-grant local gateway owns revocation."""
import select
import socket
import ssl
import struct
import threading
import time

from .gateway import close_socket
from .store import tls_fingerprint


GRANT = struct.Struct("!Q")
HELLO = b"DL01"
ACCEPT = b"\x01"
DEADLINE = 5


def read_exact(sock, length):
    data = bytearray()
    end = time.monotonic() + DEADLINE
    while len(data) < length:
        remaining = end - time.monotonic()
        if remaining <= 0:
            raise TimeoutError()
        sock.settimeout(remaining)
        chunk = sock.recv(length - len(data))
        if not chunk:
            raise ConnectionError("peer closed")
        data += chunk
    return data


def forward(left, right):
    peers = {left: right, right: left}
    for sock in peers:
        sock.settimeout(DEADLINE)
    while True:
        pending = [s for s in peers if isinstance(s, ssl.SSLSocket) and s.pending()]
        ready, _, _ = select.select(list(peers), [], [], 0 if pending else 1)
        for sock in set(ready + pending):
            data = sock.recv(65536)
            if not data:
                return
            peers[sock].sendall(data)


class Relay:
    def __init__(self, config, limit=48):
        self.config = config
        self.lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(limit)
        self.routes = {}
        self.context = self.new_context([])
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE if hasattr(socket, "SO_EXCLUSIVEADDRUSE")
                                   else socket.SO_REUSEADDR, 1)
            self.socket.bind((config.bind, config.port))
            self.socket.listen(32)
            self.socket.settimeout(0.5)
        except OSError:
            self.socket.close()
            raise
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._listen, daemon=True, name="tls-relay")
        self.thread.start()

    @staticmethod
    def validate(config, rows=()):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        ctx.options |= ssl.OP_NO_TICKET
        ctx.load_cert_chain(config.cert, config.key)
        if rows:
            ctx.load_verify_locations(cadata="\n".join(r["public_key"] for r in rows))
        return ctx

    def new_context(self, rows):
        return self.validate(self.config, rows)

    def replace(self, rows):
        ctx = self.new_context(rows)
        with self.lock:
            self.context = ctx
            self.routes = {(r["fingerprint"], r["id"]): r["port"] for r in rows}

    def deny_all(self):
        with self.lock:
            self.routes = {}

    def _listen(self):
        while not self.stopped.is_set():
            try:
                conn, _ = self.socket.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            if not self.slots.acquire(False):
                close_socket(conn)
                continue
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, raw):
        try:
            with self.lock:
                if not self.routes:
                    return
                ctx = self.context
            raw.settimeout(DEADLINE)
            with ctx.wrap_socket(raw, server_side=True) as secure:
                fp = tls_fingerprint(secure.getpeercert(binary_form=True))
                hello = read_exact(secure, len(HELLO) + GRANT.size)
                if hello[:len(HELLO)] != HELLO:
                    return
                grant, = GRANT.unpack(hello[len(HELLO):])
                with self.lock:
                    port = self.routes.get((fp, grant))
                if port is None:
                    return
                with socket.create_connection(("127.0.0.1", port), DEADLINE) as backend:
                    secure.sendall(ACCEPT)
                    forward(secure, backend)
        except (OSError, ValueError):
            pass
        finally:
            close_socket(raw)
            self.slots.release()

    def close(self):
        self.deny_all()
        self.stopped.set()
        close_socket(self.socket)
        self.thread.join(0.75)


def client_context(ca, cert, key):
    ctx = ssl.create_default_context(cafile=str(ca))
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cert, key)
    return ctx


def client_connect(context, host, port, grant):
    if not context.check_hostname or context.verify_mode != ssl.CERT_REQUIRED:
        raise ValueError("Relay server certificate verification is required")
    raw = socket.create_connection((host, port), DEADLINE)
    try:
        secure = context.wrap_socket(raw, server_hostname=host)
        try:
            secure.sendall(HELLO + GRANT.pack(grant))
            if read_exact(secure, 1) != ACCEPT:
                raise ConnectionError("grant rejected")
        except (OSError, ValueError):
            secure.close()
            raise
    except (OSError, ValueError):
        raw.close()
        raise
    return secure


def run_client(host, port, grant, local_port, cert, key, ca):
    if not 1 <= grant < 2**63 or not 1 <= local_port <= 65535 or not 1 <= port <= 65535:
        raise ValueError("Invalid relay port or grant")
    ctx = client_context(ca, cert, key)
    slots = threading.BoundedSemaphore(8)

    def handle(connection):
        try:
            with connection, client_connect(ctx, host, port, grant) as link:
                forward(connection, link)
        except (OSError, ValueError):
            print("DroidLatch: relay rejected or disconnected", flush=True)
        finally:
            slots.release()

    with socket.create_server(("127.0.0.1", local_port)) as listener:
        print(f"DroidLatch: adb connect 127.0.0.1:{local_port}", flush=True)
        while True:
            connection, _ = listener.accept()
            if slots.acquire(False):
                threading.Thread(target=handle, args=(connection,), daemon=True).start()
            else:
                connection.close()
