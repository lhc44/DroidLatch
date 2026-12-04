"""Visual device provisioning with independent, unprivileged FRP instances."""
from contextlib import contextmanager, suppress
import json
import logging
import os
import secrets
import sqlite3
import ssl
import subprocess
import threading

from .config import BridgeConnection, Device
from .store import PolicyError


SCHEMA = """
CREATE TABLE IF NOT EXISTS managed(
 id TEXT PRIMARY KEY, label TEXT NOT NULL, slot INTEGER NOT NULL UNIQUE,
 enabled INTEGER NOT NULL DEFAULT 1,
 token TEXT NOT NULL, secret TEXT NOT NULL, pair_secret TEXT NOT NULL
);
"""


def check_prerequisites(c):
    for p in (c.frps, c.frpc, c.cert, c.key, c.ca):
        if not p.is_file():
            raise ValueError(f"Missing managed phone input: {p}")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(c.cert, c.key)
    ca = c.ca.read_text(encoding="ascii")
    if len(ca) > 12000:
        raise ValueError("Managed phone public CA is oversized")
    ssl.PEM_cert_to_DER_cert(ca)
    ssl.create_default_context(cafile=str(c.ca))
    return ca


class ManagedPhones:
    def __init__(self, config, root, spawn=subprocess.Popen, reserved=()):
        self.c, self.root, self.spawn = config, root, spawn
        self.reserved = frozenset(reserved)
        self.ca = check_prerequisites(config)
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name != "nt" and (root.stat().st_mode & 0o077):
            raise ValueError("Managed phone credential directory must have mode 0700")
        self.lock = threading.RLock()
        self.procs = {}
        self.stopping = threading.Event()
        self.wakeup = threading.Event()
        with self.db() as db:
            db.executescript(SCHEMA)
            if db.execute("SELECT 1 FROM managed WHERE slot>=?", (config.max_devices,)).fetchone():
                raise ValueError("Managed slot limit is below existing device count")
            if self.reserved.intersection(r[0] for r in db.execute("SELECT id FROM managed")):
                raise ValueError("An existing managed device ID overlaps a static device")
        self.thread = threading.Thread(target=self._watch, daemon=True, name="managed-frp")

    @contextmanager
    def db(self):
        conn = sqlite3.connect(self.root / "managed.sqlite3", timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def start(self):
        self.thread.start()

    def cards(self):
        with self.lock, self.db() as db:
            return [dict(r) for r in db.execute("SELECT id,label,slot,enabled FROM managed ORDER BY slot")]

    def inventory(self):
        return {r["id"]: Device(r["id"], r["label"], self.c.visitor_start + 2*r["slot"], "native-tls",
                               BridgeConnection(self.c.host, self.c.frp_start + r["slot"],
                                                self.c.visitor_start + 2*r["slot"] + 1))
                for r in self.cards()}

    def sync_access(self, paused):
        """Apply the registry policy to the listeners owned by this provider."""
        with self.lock, self.db() as db:
            for row in list(db.execute("SELECT id,enabled FROM managed")):
                ident = row["id"]
                enabled = ident not in paused
                if enabled != bool(row["enabled"]):
                    db.execute("UPDATE managed SET enabled=? WHERE id=?", (int(enabled), ident))
                    if not enabled:
                        self._stop(ident)
                    self.wakeup.set()

    def profile(self, r):
        return json.dumps({"host": self.c.host, "server_port": self.c.frp_start + r["slot"],
                           "token": r["token"], "proxy": r["id"], "secret": r["secret"], "ca_pem": self.ca,
                           "pairing_proxy": r["id"] + "-pair", "pairing_secret": r["pair_secret"]}, separators=(",", ":"))

    def add(self, label):
        label = label.strip()
        if not 1 <= len(label) <= 48 or any(ord(c) < 32 or ord(c) == 127 for c in label):
            raise PolicyError("设备名称须为 1–48 个可显示字符")
        with self.lock, self.db() as db:
            registered = list(db.execute("SELECT id,slot FROM managed"))
            used = {row["slot"] for row in registered}
            taken = self.reserved.union(r["id"] for r in registered)
            ident = "phone-" + secrets.token_hex(6)
            while ident in taken:
                ident = "phone-" + secrets.token_hex(6)
            slot = next((p for p in range(self.c.max_devices) if p not in used), None)
            if slot is None:
                raise PolicyError("设备名额已满；先删除不再使用的停用设备")
            db.execute("INSERT INTO managed VALUES(?,?,?,1,?,?,?)",
                       (ident, label, slot, *(secrets.token_urlsafe(36) for i in range(3))))
            r = db.execute("SELECT * FROM managed WHERE id=?", (ident,)).fetchone()
        self.wakeup.set()
        return ident, self.profile(r)

    def existing_profile(self, ident):
        with self.lock, self.db() as db:
            row = db.execute("SELECT * FROM managed WHERE id=?", (ident,)).fetchone()
            if row is None:
                raise PolicyError("未知桥接设备")
            return self.profile(row)

    def update(self, ident, action):
        profile = None
        with self.lock, self.db() as db:
            r = db.execute("SELECT * FROM managed WHERE id=?", (ident,)).fetchone()
            if not r:
                raise PolicyError("未知设备")
            if action == "rotate":
                db.execute("UPDATE managed SET token=?,secret=?,pair_secret=? WHERE id=?",
                           (*(secrets.token_urlsafe(36) for i in range(3)), ident))
                self._stop(ident)
                profile = self.profile(db.execute("SELECT * FROM managed WHERE id=?", (ident,)).fetchone())
            elif action == "remove" and not r["enabled"]:
                db.execute("DELETE FROM managed WHERE id=?", (ident,))
                self._stop(ident)
                for suffix in ("frps.toml", "frpc.toml"):
                    (self.root / (ident + "-" + suffix)).unlink(missing_ok=True)
            else:
                raise PolicyError("设备状态不允许该操作")
        self.wakeup.set()
        return profile

    def render(self, row):
        ident, slot = row["id"], row["slot"]
        front, back = self.c.frp_start + slot, self.c.visitor_start + 2 * slot
        q = lambda v: json.dumps(str(v), ensure_ascii=False)
        auth = f'auth.method="token"\nauth.token={q(row["token"])}\n'
        # The only allowed ordinary TCP proxy port is already occupied by this frps listener.
        # STCP needs no public proxy port; the public socket only accepts FRP control connections.
        server = (f'bindAddr={q(self.c.bind)}\nbindPort={front}\nproxyBindAddr="127.0.0.1"\n'
                  f'allowPorts=[{{single={front}}}]\nlog.level="warn"\n{auth}transport.tls.force=true\n'
                  f'transport.tls.certFile={q(self.c.cert)}\ntransport.tls.keyFile={q(self.c.key)}\n')
        visitor = (f'serverAddr="127.0.0.1"\nserverPort={front}\nloginFailExit=false\nlog.level="warn"\n{auth}'
                   f'transport.tls.enable=true\ntransport.tls.serverName={q(self.c.host)}\n'
                   f'transport.tls.trustedCaFile={q(self.c.ca)}\n')
        for offset, suffix, key in ((0, "", "secret"), (1, "-pair", "pair_secret")):
            visitor += (f'\n[[visitors]]\nname={q(ident+suffix+"-v")}\ntype="stcp"\nserverName={q(ident+suffix)}\n'
                        f'secretKey={q(row[key])}\nbindAddr="127.0.0.1"\nbindPort={back+offset}\n')
        return server, visitor

    def _stop(self, ident):
        procs = self.procs.pop(ident, ())
        for process in procs:
            if process.poll() is None:
                with suppress(OSError):
                    process.terminate()
        for process in procs:
            with suppress(OSError):
                try:
                    process.wait(timeout=0.7)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=1)

    def _sync(self):
        with self.lock, self.db() as db:
            wanted = {r["id"]: r for r in db.execute("SELECT * FROM managed WHERE enabled=1")}
            for ident in list(self.procs):
                if ident not in wanted or any(p.poll() is not None for p in self.procs[ident]):
                    self._stop(ident)
            for ident, row in wanted.items():
                if ident in self.procs:
                    continue
                self.procs[ident] = []
                try:
                    for exe, suffix, body in zip((self.c.frps, self.c.frpc), ("frps.toml", "frpc.toml"), self.render(row)):
                        file = self.root / (ident + "-" + suffix)
                        file.write_text(body, encoding="utf-8")
                        file.chmod(0o600)
                        self.procs[ident].append(self.spawn([str(exe), "-c", str(file)], stdin=subprocess.DEVNULL,
                                                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
                except OSError:
                    self._stop(ident)
                    logging.warning("Managed FRP worker failed for %s", ident)

    def _watch(self):
        while not self.stopping.is_set():
            try:
                self._sync()
            except (OSError, sqlite3.Error):
                logging.exception("Managed phone worker error")
            self.wakeup.wait(5)
            self.wakeup.clear()

    def close(self):
        self.stopping.set()
        self.wakeup.set()
        if self.thread.is_alive():
            self.thread.join(4)
        with self.lock:
            for ident in list(self.procs):
                self._stop(ident)
