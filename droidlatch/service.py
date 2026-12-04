from collections import OrderedDict
from contextlib import suppress
import hashlib
import hmac
import logging
import secrets
import threading
import time

from .gateway import Gateway, publish_keys
from .control import PhoneControl
from .native import NativeEndpoint
from .managed import ManagedPhones
from .probe import DeviceMonitor
from .relay import Relay
from .store import PolicyError, Store, token_hash


def password_hash(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    value = hashlib.scrypt(password.encode(), salt=salt, n=32768, r=8, p=1, maxmem=64 * 1024 * 1024, dklen=32)
    return "scrypt$" + salt.hex() + "$" + value.hex()



class Sessions:
    def __init__(self):
        self.lock = threading.Lock()
        self.logged = {}
        self.buckets = OrderedDict()

    def allow(self, key, burst, window):
        now = time.monotonic()
        with self.lock:
            expiry, count = self.buckets.get(key, (now + window, 0))
            if now >= expiry:
                expiry, count = now + window, 0
            self.buckets[key] = (expiry, count + 1)
            self.buckets.move_to_end(key)
            if len(self.buckets) > 512:
                self.buckets.popitem(last=False)
            return count < burst

    def open(self):
        value = secrets.token_urlsafe(32)
        now = time.monotonic()
        with self.lock:
            self.logged = {k: v for k, v in self.logged.items() if v[0] > now}
            if len(self.logged) >= 24:
                self.logged.pop(next(iter(self.logged)))
            self.logged[token_hash(value)] = now + 8 * 3600, secrets.token_urlsafe(23)
        return value

    def get(self, value):
        if not value or len(value) != 43:
            return None
        with self.lock:
            record = self.logged.get(token_hash(value))
            return record[1] if record and record[0] > time.monotonic() else None

    def close(self, value):
        if value:
            with self.lock:
                self.logged.pop(token_hash(value), None)


class Service:
    def __init__(self, config):
        self.c = config
        self.lock = threading.RLock()
        self.sessions = Sessions()
        self.password_slots = threading.BoundedSemaphore(2)
        self.gate = Gateway(config.max_streams)
        # An interrupted/restarted controller must not reuse a stale SSH allow-list.
        publish_keys(self.c.keys, [])
        self.store = Store(config.db, config.start, config.end)
        self.relay = Relay(config.relay, config.max_streams) if config.relay else None
        self.control = PhoneControl(config.control) if config.control else None
        self.native = None
        self.managed = None
        self.devices = dict(config.devices)
        self.monitor = None
        self.fault = False
        try:
            if config.managed:
                self.managed = ManagedPhones(config.managed, config.db.parent / "managed-phones", reserved=config.devices)
            if config.native:
                self.native = NativeEndpoint(config.native, config.devices[config.native.device].port)
            self.reconcile()
        except Exception:
            if self.managed:
                self.managed.close()
            if self.native:
                self.native.close()
            if self.relay:
                self.relay.close()
            raise
        self.monitor = DeviceMonitor(self.devices, self.store)
        self.monitor.start()
        if self.managed:
            self.managed.start()

    def login(self, candidate):
        if not 1 <= len(candidate) <= 256:
            return None
        expected = self.c.digest
        if not self.password_slots.acquire(False):
            raise PolicyError("登录通道正忙，请稍后再试")
        try:
            actual = password_hash(candidate, bytes.fromhex(expected.split("$")[1]))
        finally:
            self.password_slots.release()
        if hmac.compare_digest(actual, expected):
            return self.sessions.open()
        return None

    def reconcile(self):
        with self.lock:
            self.devices = {**(self.managed.devices() if self.managed else {}), **self.c.devices}
            if self.monitor:
                self.monitor.update_devices(self.devices)
            enabled = self.store.settings()["enabled"]
            if not enabled:
                self.controls_enabled(False)
            rows = self.store.grants("approved") if enabled else []
            rows = [r for r in rows if r["fingerprint"].startswith("TLS-SHA256:") == bool(self.relay)]
            wanted = {r["id"]: (r["port"], self.devices[r["device"]].port)
                      for r in rows if r["device"] in self.devices and self.c.start <= r["port"] <= self.c.end}
            usable = self.gate.replace(wanted)
            try:
                active = [r for r in rows if r["id"] in usable]
                if self.relay:
                    self.relay.replace(active)
                else:
                    publish_keys(self.c.keys, active)
                self.fault = False
                self.controls_enabled(enabled)
            except OSError:
                self.fault = True
                self.controls_enabled(False)
                self.gate.close()
                if self.relay:
                    self.relay.deny_all()
                with suppress(OSError):
                    publish_keys(self.c.keys, [])
                logging.error("Access policy could not be published; all data streams were closed")
                raise PolicyError("授权表写入失败，所有连接已关闭") from None

    def controls_enabled(self, enabled):
        if self.control:
            self.control.set_enabled(enabled)
        if self.native:
            self.native.set_enabled(enabled)

    def mutate(self, action, args):
        with self.lock:
            if isinstance(action, str) and action.startswith("device-"):
                if not self.managed:
                    raise PolicyError("未启用设备管理")
                if action == "device-add":
                    ident, profile = self.managed.add(args.get("label", ""))
                elif action in {"device-pause", "device-resume", "device-rotate", "device-remove"}:
                    ident = args.get("id", "")
                    profile = self.managed.update(ident, action.removeprefix("device-"))
                    if action == "device-remove":
                        self.reconcile()
                        self.store.retire_device(ident)
                else:
                    raise PolicyError("未知设备操作")
                self.store.event(action, ident)
                self.reconcile()
                return {"device": ident, "profile": profile} if profile else None
            if action in {"enabled", "intake"}:
                if args.get("value") not in {"0", "1"}:
                    raise PolicyError("开关参数无效")
                self.store.toggle(action, args["value"] == "1")
            elif action in {"approved", "rejected", "revoked"}:
                try:
                    ident = int(args.get("id", ""))
                    if not 1 <= ident < 2 ** 63:
                        raise ValueError()
                except ValueError:
                    raise PolicyError("无效申请") from None
                self.store.grant(ident, action)
            elif action == "invite":
                if args.get("device") not in self.devices:
                    raise PolicyError("未知设备")
                return self.store.invite(args["device"])
            else:
                raise PolicyError("未知管理操作")
            self.reconcile()
            return None

    def close(self):
        with self.lock:
            self.controls_enabled(False)
            if self.native:
                self.native.close()
            self.gate.close()
            if self.relay:
                self.relay.close()
            if self.managed:
                self.managed.close()
            with suppress(OSError):
                publish_keys(self.c.keys, [])
        self.monitor.close()
