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
NATIVE_DISCOVERY_PENDING_LIMIT = 16
NATIVE_DISCOVERY_MAX_PER_IP = 4
NATIVE_DISCOVERY_LIFETIME = 12 * 60 * 60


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
CREATE TABLE IF NOT EXISTS grant_aliases(
 grant_id INTEGER PRIMARY KEY REFERENCES grants(id), alias TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS live_key
 ON grants(device,fingerprint) WHERE state IN ('pending','approved');
CREATE TABLE IF NOT EXISTS audit(
 id INTEGER PRIMARY KEY, at INTEGER NOT NULL, event TEXT NOT NULL, subject TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS device_health(device TEXT PRIMARY KEY, last_seen INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS configured_device_settings(
 device TEXT PRIMARY KEY, label TEXT, paused INTEGER NOT NULL DEFAULT 0 CHECK(paused IN (0,1)));
CREATE TABLE IF NOT EXISTS retired_configured_devices(device TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS device_join_links(device TEXT PRIMARY KEY, secret TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS public_adb_devices(
 device TEXT PRIMARY KEY, port INTEGER UNIQUE, enabled INTEGER NOT NULL CHECK(enabled IN (0,1)));
CREATE TABLE IF NOT EXISTS grant_request_info(
 grant_id INTEGER PRIMARY KEY REFERENCES grants(id), fixed INTEGER NOT NULL, source TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS native_discovery(
 grant_id INTEGER PRIMARY KEY REFERENCES grants(id), expires INTEGER NOT NULL);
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

    def public_adb_devices(self):
        with self.connect() as db:
            return {r["device"]: (r["port"], bool(r["enabled"]))
                    for r in db.execute("SELECT device,port,enabled FROM public_adb_devices")}

    def set_public_adb(self, device, enabled, *, fixed=False, pool=None):
        with self.connect(True) as db:
            row = db.execute("SELECT port FROM public_adb_devices WHERE device=?", (device,)).fetchone()
            port = row["port"] if row else None
            if enabled and not fixed:
                if pool is None:
                    raise PolicyError("未配置公网 ADB 端口范围")
                start, end = pool
                if port is not None and not start <= port <= end:
                    raise PolicyError("原固定端口不在当前范围内，请恢复原范围")
                if port is None:
                    reserved = {r["port"] for r in db.execute("SELECT port FROM public_adb_devices WHERE port IS NOT NULL")}
                    port = next((p for p in range(start, end + 1) if p not in reserved), None)
                    if port is None:
                        raise PolicyError("公网 ADB 固定端口已用完，请扩大端口范围")
            db.execute("INSERT INTO public_adb_devices(device,port,enabled) VALUES(?,?,?) "
                       "ON CONFLICT(device) DO UPDATE SET port=excluded.port,enabled=excluded.enabled",
                       (device, port, int(enabled)))
            self._audit(db, "device-public-adb-on" if enabled else "device-public-adb-off", device)

    def event(self, event, subject):
        with self.connect(True) as db:
            self._audit(db, event, str(subject))

    def settings(self):
        with self.connect() as db:
            return {r["key"]: bool(r["value"]) for r in db.execute("SELECT * FROM settings")}

    def last_seen(self):
        with self.connect() as db:
            return dict(db.execute("SELECT device,last_seen FROM device_health"))

    # Keep the on-disk table name so an older deployment can still read pauses for config entries.
    def device_settings(self):
        with self.connect() as db:
            return {r["device"]: (r["label"], bool(r["paused"]))
                    for r in db.execute("SELECT * FROM configured_device_settings")}

    def seed_device_pauses(self, devices):
        # Only import provider state on first use; never overwrite the registry policy.
        with self.connect(True) as db:
            db.executemany("INSERT OR IGNORE INTO configured_device_settings(device,paused) VALUES (?,1)",
                           ((ident,) for ident in devices))

    def pause_device(self, device, paused):
        with self.connect(True) as db:
            db.execute("INSERT INTO configured_device_settings(device,paused) VALUES (?,?) "
                       "ON CONFLICT(device) DO UPDATE SET paused=excluded.paused", (device, int(paused)))
            self._audit(db, "device-pause" if paused else "device-resume", device)

    def retired_devices(self):
        with self.connect() as db:
            return {r["device"] for r in db.execute("SELECT device FROM retired_configured_devices")}

    def device_link(self, device, *, renew=False):
        with self.connect(True) as db:
            row = db.execute("SELECT secret FROM device_join_links WHERE device=?", (device,)).fetchone()
            if not renew and row:
                return row["secret"]
            secret = secrets.token_urlsafe(32)
            db.execute("INSERT INTO device_join_links VALUES (?,?) "
                       "ON CONFLICT(device) DO UPDATE SET secret=excluded.secret", (device, secret))
            self._audit(db, "device-link", device)
            return secret

    def linked_device(self, secret):
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", secret):
            return None
        with self.connect() as db:
            row = db.execute("SELECT device FROM device_join_links WHERE secret=?", (secret,)).fetchone()
            return row["device"] if row else None

    def rename_device(self, device, label):
        label = label.strip()
        if not 1 <= len(label) <= 64 or not label.isprintable():
            raise PolicyError("手机名称须为 1–64 个可显示字符")
        with self.connect(True) as db:
            db.execute("INSERT INTO configured_device_settings(device,label) VALUES (?,?) "
                       "ON CONFLICT(device) DO UPDATE SET label=excluded.label", (device, label))
            self._audit(db, "device-rename", device)

    @staticmethod
    def _require_unpaused(db, device):
        row = db.execute("SELECT paused FROM configured_device_settings WHERE device=?", (device,)).fetchone()
        if row and row["paused"]:
            raise PolicyError("这台手机已暂停远程访问")

    @staticmethod
    def _expire_discoveries(db, now):
        # Never reuse grant IDs: an old approval form must not approve another request.
        db.execute("UPDATE grants SET state='expired',updated=? WHERE state='pending' AND id IN "
                   "(SELECT grant_id FROM native_discovery WHERE expires<=?)", (now, now))

    def discover_native(self, device, key, fingerprint, source):
        """Record a TLS-proven ADB identity without approving or forwarding it."""
        now = int(time.time())
        with self.connect(True) as db:
            if db.execute("SELECT count(*) FROM settings WHERE key IN ('enabled','intake') AND value=1").fetchone()[0] != 2:
                return False
            self._require_unpaused(db, device)
            self._expire_discoveries(db, now)
            if db.execute("SELECT 1 FROM grants WHERE device=? AND fingerprint=? "
                          "AND state IN ('pending','approved')", (device, fingerprint)).fetchone():
                return False
            cap = db.execute("SELECT count(*), count(CASE WHEN i.source=? THEN 1 END) FROM grants g "
                             "JOIN native_discovery n ON n.grant_id=g.id JOIN grant_request_info i ON i.grant_id=g.id "
                             "WHERE g.state='pending'", (source,)).fetchone()
            if cap[0] >= NATIVE_DISCOVERY_PENDING_LIMIT or cap[1] >= NATIVE_DISCOVERY_MAX_PER_IP:
                return False
            name = "ADB 电脑 · " + fingerprint.split(":", 1)[1][:8]
            grant_id = db.execute("INSERT INTO grants(name,device,public_key,fingerprint,receipt,state,created,updated) "
                                  "VALUES(?,?,?,?,?,'pending',?,?)",
                                  (name, device, key, fingerprint, token_hash(secrets.token_urlsafe(32)), now, now)).lastrowid
            db.execute("INSERT INTO grant_request_info VALUES (?,?,?)", (grant_id, 1, source))
            db.execute("INSERT INTO native_discovery VALUES (?,?)", (grant_id, now + NATIVE_DISCOVERY_LIFETIME))
            self._audit(db, "native-requested", str(grant_id))
            return True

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
            self._require_unpaused(db, device)
            db.execute("DELETE FROM invites WHERE expires<?", (int(time.time()),))
            db.execute("INSERT INTO invites(hash,device,expires) VALUES(?,?,?)",
                       (token_hash(value), device, int(time.time()) + minutes * 60))
            self._audit(db, "invite_created", device)
        return value

    def apply(self, token, name, key, *, tls=False, self_service_device=None, scope="", choices=None,
              native=False, native_devices=(), source=""):
        name = name.strip()
        if not 1 <= len(name) <= 48 or any(ord(c) < 32 or ord(c) == 127 for c in name):
            raise PolicyError("显示名称须为 1–48 个可显示字符")
        public = not token and not scope and bool(self_service_device)
        if not scope and not public and not re.fullmatch(r"[A-Za-z0-9_-]{30,60}", token):
            raise PolicyError("邀请无效或已过期")
        if scope and (token or not re.fullmatch(r"[A-Za-z0-9_-]{43}", scope)):
            raise PolicyError("设备申请链接无效")
        if native:
            from .adb_identity import adb_public_key
            key, fp = adb_public_key(key)
        else:
            key, fp = tls_certificate(key) if tls else ssh_key(key)
        receipt, now = secrets.token_urlsafe(32), int(time.time())
        with self.connect(True) as db:
            if not db.execute("SELECT value FROM settings WHERE key='intake'").fetchone()[0]:
                raise PolicyError("目前不接受新申请")
            self._expire_discoveries(db, now)
            if scope:
                row = db.execute("SELECT device FROM device_join_links WHERE secret=?", (scope,)).fetchone()
                if not row:
                    raise PolicyError("此设备申请链接已作废")
                device = row["device"]
            elif public:
                device = self_service_device
            else:
                invite = db.execute("SELECT * FROM invites WHERE hash=? AND expires>=? AND used=0",
                                    (token_hash(token), now)).fetchone()
                if not invite:
                    raise PolicyError("邀请无效或已过期")
                device = invite["device"]
            if not public and self_service_device and device != self_service_device:
                raise PolicyError("此邀请仅适用于指定手机")
            if choices is not None and device not in choices:
                raise PolicyError("这台手机已移除或不可申请")
            if native and device not in native_devices:
                raise PolicyError("这台手机未启用公网原生 ADB")
            self._require_unpaused(db, device)
            if db.execute("SELECT 1 FROM grants WHERE device=? AND fingerprint=? AND state IN ('pending','approved')",
                          (device, fp)).fetchone():
                raise PolicyError("这个身份已申请或已获授权，请保留原查询链接")
            if (public or scope) and db.execute("SELECT count(*) FROM grants WHERE state='pending'").fetchone()[0] >= SELF_SERVICE_PENDING_LIMIT:
                raise PolicyError("待审批队列已满，请稍后再试或联系管理员")
            row = db.execute("""INSERT INTO grants(name,device,public_key,fingerprint,receipt,state,created,updated)
                                VALUES(?,?,?,?,?,'pending',?,?)""",
                             (name, device, key, fp, token_hash(receipt), now, now))
            db.execute("INSERT INTO grant_request_info VALUES (?,?,?)", (row.lastrowid, int(not public), source))
            if not public and not scope:
                db.execute("UPDATE invites SET used=1 WHERE hash=?", (invite["hash"],))
            self._audit(db, "requested", str(row.lastrowid))
        return receipt

    def grant(self, ident, new_state, *, device="", choices=None, native_devices=()):
        transitions = {"approved": ("pending",), "rejected": ("pending",), "revoked": ("approved",)}
        with self.connect(True) as db:
            self._expire_discoveries(db, int(time.time()))
            row = db.execute("SELECT * FROM grants WHERE id=?", (ident,)).fetchone()
            if not row or row["state"] not in transitions.get(new_state, ()):
                raise PolicyError("申请状态已变更，请刷新")
            port = row["port"]
            target = row["device"]
            if new_state == "approved":
                meta = db.execute("SELECT fixed FROM grant_request_info WHERE grant_id=?", (ident,)).fetchone()
                if device and device != target:
                    if not meta or meta["fixed"]:
                        raise PolicyError("此申请已锁定目标手机")
                    target = device
                if choices is not None and target not in choices:
                    raise PolicyError("目标手机不可用")
                self._require_unpaused(db, target)
                if row["fingerprint"].startswith("ADB-SHA256:"):
                    if target not in native_devices:
                        raise PolicyError("目标手机未启用公网原生 ADB")
                    if db.execute("SELECT count(*) FROM grants WHERE device=? AND state='approved' "
                                  "AND fingerprint LIKE 'ADB-SHA256:%'", (target,)).fetchone()[0] >= 128:
                        raise PolicyError("这台手机已达到原生 ADB 授权上限")
                else:
                    port = max(db.execute("SELECT COALESCE(MAX(port),0) FROM grants").fetchone()[0] + 1, self.start)
                    if port > self.end:
                        raise PolicyError("可分配端口已用完；历史端口不复用")
            try:
                db.execute("UPDATE grants SET state=?,port=?,device=?,updated=? WHERE id=?",
                           (new_state, port, target, int(time.time()), ident))
            except sqlite3.IntegrityError:
                raise PolicyError("目标手机已存在这个身份的有效申请或授权") from None
            self._audit(db, new_state, str(ident))

    def set_grant_alias(self, ident, value):
        if not isinstance(value, str) or (value and not value.isprintable()):
            raise PolicyError("别名只接受单行文字")
        alias = value.strip()
        if len(alias) > 60:
            raise PolicyError("别名不能超过 60 个字符")
        with self.connect(True) as db:
            grant = db.execute("SELECT state FROM grants WHERE id=?", (ident,)).fetchone()
            if grant is None or grant["state"] != "approved":
                raise PolicyError("只能编辑已授权访客的别名")
            prior = db.execute("SELECT alias FROM grant_aliases WHERE grant_id=?", (ident,)).fetchone()
            if alias == (prior["alias"] if prior else ""):
                return
            if alias:
                db.execute("INSERT INTO grant_aliases(grant_id,alias) VALUES(?,?) "
                           "ON CONFLICT(grant_id) DO UPDATE SET alias=excluded.alias", (ident, alias))
            else:
                db.execute("DELETE FROM grant_aliases WHERE grant_id=?", (ident,))
            self._audit(db, "grant-alias", str(ident))

    def grants(self, state=None):
        with self.connect() as db:
            sql = ("SELECT grants.*,COALESCE(grant_request_info.fixed,1) AS fixed, "
                   "COALESCE(grant_request_info.source,'') AS source, native_discovery.expires IS NOT NULL AS discovered, "
                   "COALESCE(grant_aliases.alias,'') AS alias "
                   "FROM grants LEFT JOIN grant_request_info ON grants.id=grant_request_info.grant_id "
                   "LEFT JOIN native_discovery ON grants.id=native_discovery.grant_id "
                   "LEFT JOIN grant_aliases ON grants.id=grant_aliases.grant_id "
                   "WHERE (state!='pending' OR native_discovery.expires IS NULL OR native_discovery.expires>?)")
            params = (int(time.time()),)
            if state is not None:
                sql += " AND state=?"
                params += (state,)
            rows = db.execute(sql + " ORDER BY created DESC,id DESC", params)
            return [dict(r) for r in rows]

    def retire_device(self, device, *, configured=False):
        with self.connect(True) as db:
            if configured:
                db.execute("INSERT OR IGNORE INTO retired_configured_devices VALUES (?)", (device,))
            db.execute("UPDATE invites SET used=1 WHERE device=?", (device,))
            db.execute("DELETE FROM device_join_links WHERE device=?", (device,))
            db.execute("UPDATE grants SET state=CASE state WHEN 'approved' THEN 'revoked' ELSE 'rejected' END,updated=? "
                       "WHERE device=? AND state IN ('approved','pending')", (int(time.time()), device))
            db.execute("DELETE FROM configured_device_settings WHERE device=?", (device,))

    def receipt(self, token):
        if not re.fullmatch(r"[A-Za-z0-9_-]{36,56}", token):
            return None
        with self.connect() as db:
            row = db.execute("SELECT * FROM grants WHERE receipt=?", (token_hash(token),)).fetchone()
            return dict(row) if row else None

    def audit(self, limit=30):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))]
