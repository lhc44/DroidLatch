"""Authorization policy. Grant ports are never recycled."""
import base64
from contextlib import contextmanager
import hashlib
import re
import secrets
import sqlite3
import ssl
import struct
import time


class PolicyError(ValueError):
    pass


SELF_SERVICE_PENDING_LIMIT = 32


def token_hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def ssh_key(text):
    if len(text) > 10000 or any(ch in text for ch in "\r\n\0"):
        raise PolicyError("请粘贴单行 OpenSSH 公钥，不要粘贴私钥")
    parts = text.strip().split(None, 2)
    if len(parts) < 2 or parts[0] not in {"ssh-ed25519", "ssh-rsa", "ecdsa-sha2-nistp256"}:
        raise PolicyError("仅接受 Ed25519、RSA 或 P-256 OpenSSH 公钥")
    try:
        raw = base64.b64decode(parts[1], validate=True)
        pos = 0
        fields = []
        while pos < len(raw):
            if pos + 4 > len(raw):
                raise ValueError()
            n = struct.unpack(">I", raw[pos:pos + 4])[0]
            pos += 4
            if n > len(raw) - pos or len(fields) > 3:
                raise ValueError()
            fields.append(raw[pos:pos + n])
            pos += n
        kind = parts[0].encode()
        if not fields or fields[0] != kind:
            raise ValueError()
        valid = ((kind == b"ssh-ed25519" and len(fields) == 2 and len(fields[1]) == 32)
                 or (kind == b"ssh-rsa" and len(fields) == 3 and 2048 <= int.from_bytes(fields[2], "big").bit_length() <= 8192
                     and len(fields[1]) <= 8 and int.from_bytes(fields[1], "big") >= 3)
                 or (kind == b"ecdsa-sha2-nistp256" and len(fields) == 3 and fields[1] == b"nistp256"
                     and len(fields[2]) == 65 and fields[2][0] == 4))
        if not valid:
            raise ValueError()
    except (ValueError, IndexError, struct.error):
        raise PolicyError("公钥格式无效") from None
    canonical = base64.b64encode(raw).decode()
    fp = "SHA256:" + base64.b64encode(hashlib.sha256(raw).digest()).decode().rstrip("=")
    return parts[0] + " " + canonical, fp


def tls_fingerprint(der):
    return "TLS-SHA256:" + base64.b64encode(hashlib.sha256(der).digest()).decode().rstrip("=")


def tls_certificate(text):
    text = text.strip().replace("\r\n", "\n")
    m = re.fullmatch(r"-----BEGIN CERTIFICATE-----\n([A-Za-z0-9+/=\n]+)\n-----END CERTIFICATE-----", text)
    if len(text) > 10000 or not m:
        raise PolicyError("请粘贴一张 PEM 格式的客户端证书，不要粘贴私钥")
    try:
        der = base64.b64decode(m[1].replace("\n", ""), validate=True)
        canonical = ssl.DER_cert_to_PEM_cert(der)
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_verify_locations(cadata=canonical)
    except (ValueError, ssl.SSLError):
        raise PolicyError("客户端证书格式无效") from None
    return canonical, tls_fingerprint(der)


SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value INTEGER NOT NULL);
INSERT OR IGNORE INTO settings VALUES('enabled',0);
INSERT OR IGNORE INTO settings VALUES('intake',0);
CREATE TABLE IF NOT EXISTS invites(
 hash TEXT PRIMARY KEY, device TEXT NOT NULL, expires INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS grants(
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, device TEXT NOT NULL, public_key TEXT NOT NULL,
 fingerprint TEXT NOT NULL, receipt TEXT NOT NULL UNIQUE, state TEXT NOT NULL,
 port INTEGER UNIQUE, created INTEGER NOT NULL, updated INTEGER NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS live_key
 ON grants(device,fingerprint) WHERE state IN ('pending','approved');
CREATE TABLE IF NOT EXISTS audit(
 id INTEGER PRIMARY KEY, at INTEGER NOT NULL, event TEXT NOT NULL, subject TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS device_health(device TEXT PRIMARY KEY, last_seen INTEGER NOT NULL);
"""


class Store:
    def __init__(self, path, start, end):
        self.path, self.start, self.end = path, start, end
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def connect(self, write=False):
        db = sqlite3.connect(self.path, timeout=8)
        try:
            with db:
                db.row_factory = sqlite3.Row
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    @staticmethod
    def _audit(db, event, subject):
        db.execute("INSERT INTO audit(at,event,subject) VALUES(?,?,?)", (int(time.time()), event, subject[:160]))

    def event(self, event, subject):
        with self.connect(True) as db:
            self._audit(db, event, str(subject))

    def settings(self):
        with self.connect() as db:
            return {r["key"]: bool(r["value"]) for r in db.execute("SELECT * FROM settings")}

    def last_seen(self):
        with self.connect() as db:
            return dict(db.execute("SELECT device,last_seen FROM device_health"))

    def save_last_seen(self, devices):
        with self.connect(True) as db:
            db.executemany("INSERT INTO device_health VALUES (?,?) ON CONFLICT(device) DO UPDATE "
                           "SET last_seen=MAX(last_seen,excluded.last_seen)", devices.items())

    def toggle(self, key, on):
        if key not in ("enabled", "intake"):
            raise PolicyError("未知开关")
        with self.connect(True) as db:
            db.execute("UPDATE settings SET value=? WHERE key=?", (int(on), key))
            if key == "intake" and not on:
                db.execute("UPDATE invites SET used=1 WHERE used=0")
            self._audit(db, key + ("_on" if on else "_off"), "global")

    def invite(self, device, minutes=15):
        value = secrets.token_urlsafe(26)
        with self.connect(True) as db:
            if not db.execute("SELECT value FROM settings WHERE key='intake'").fetchone()[0]:
                raise PolicyError("先打开「接受新申请」")
            db.execute("DELETE FROM invites WHERE expires<?", (int(time.time()),))
            db.execute("INSERT INTO invites(hash,device,expires) VALUES(?,?,?)",
                       (token_hash(value), device, int(time.time()) + minutes * 60))
            self._audit(db, "invite_created", device)
        return value

    def apply(self, token, name, key, *, tls=False, self_service_device=None):
        name = name.strip()
        if not 1 <= len(name) <= 48 or any(ord(c) < 32 or ord(c) == 127 for c in name):
            raise PolicyError("显示名称须为 1–48 个可显示字符")
        public = not token and tls and bool(self_service_device)
        if not public and not re.fullmatch(r"[A-Za-z0-9_-]{30,60}", token):
            raise PolicyError("邀请无效或已过期")
        key, fp = tls_certificate(key) if tls else ssh_key(key)
        receipt, now = secrets.token_urlsafe(32), int(time.time())
        with self.connect(True) as db:
            if not db.execute("SELECT value FROM settings WHERE key='intake'").fetchone()[0]:
                raise PolicyError("目前不接受新申请")
            if public:
                device = self_service_device
            else:
                invite = db.execute("SELECT * FROM invites WHERE hash=? AND expires>=? AND used=0",
                                    (token_hash(token), now)).fetchone()
                if not invite:
                    raise PolicyError("邀请无效或已过期")
                device = invite["device"]
            if db.execute("SELECT 1 FROM grants WHERE device=? AND fingerprint=? AND state IN ('pending','approved')",
                          (device, fp)).fetchone():
                raise PolicyError("这个身份已申请或已获授权，请保留原查询链接")
            if public and db.execute("SELECT count(*) FROM grants WHERE state='pending'").fetchone()[0] >= SELF_SERVICE_PENDING_LIMIT:
                raise PolicyError("待审批队列已满，请稍后再试或联系管理员")
            row = db.execute("""INSERT INTO grants(name,device,public_key,fingerprint,receipt,state,created,updated)
                                VALUES(?,?,?,?,?,'pending',?,?)""",
                             (name, device, key, fp, token_hash(receipt), now, now))
            if not public:
                db.execute("UPDATE invites SET used=1 WHERE hash=?", (invite["hash"],))
            self._audit(db, "requested", str(row.lastrowid))
        return receipt

    def grant(self, ident, new_state):
        transitions = {"approved": ("pending",), "rejected": ("pending",), "revoked": ("approved",)}
        with self.connect(True) as db:
            row = db.execute("SELECT * FROM grants WHERE id=?", (ident,)).fetchone()
            if not row or row["state"] not in transitions.get(new_state, ()):
                raise PolicyError("申请状态已变更，请刷新")
            port = row["port"]
            if new_state == "approved":
                port = max(db.execute("SELECT COALESCE(MAX(port),0) FROM grants").fetchone()[0] + 1, self.start)
                if port > self.end:
                    raise PolicyError("可分配端口已用完；历史端口不复用")
            db.execute("UPDATE grants SET state=?,port=?,updated=? WHERE id=?",
                       (new_state, port, int(time.time()), ident))
            self._audit(db, new_state, str(ident))

    def grants(self, state=None):
        with self.connect() as db:
            if state is not None:
                rows = db.execute("SELECT * FROM grants WHERE state=? ORDER BY created DESC,id DESC", (state,))
            else:
                rows = db.execute("SELECT * FROM grants ORDER BY created DESC,id DESC")
            return [dict(r) for r in rows]

    def retire_device(self, device):
        with self.connect(True) as db:
            db.execute("UPDATE invites SET used=1 WHERE device=?", (device,))
            db.execute("UPDATE grants SET state=CASE state WHEN 'approved' THEN 'revoked' ELSE 'rejected' END,updated=? "
                       "WHERE device=? AND state IN ('approved','pending')", (int(time.time()), device))

    def receipt(self, token):
        if not re.fullmatch(r"[A-Za-z0-9_-]{36,56}", token):
            return None
        with self.connect() as db:
            row = db.execute("SELECT * FROM grants WHERE receipt=?", (token_hash(token),)).fetchone()
            return dict(row) if row else None

    def audit(self, limit=30):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))]
