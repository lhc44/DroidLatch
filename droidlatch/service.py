from collections import OrderedDict
from contextlib import suppress
from dataclasses import replace
import hashlib
import hmac
import logging
import secrets
import sqlite3
import threading
import time

from .gateway import Gateway, publish_keys
from .control import PhoneControl
from .native import NativeEndpoint
from .managed import ManagedPhones
from .probe import DeviceMonitor
from .public_adb import PublicADB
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
        self.private_sessions = Sessions()
        self.native_requests = Sessions()
        self.password_slots = threading.BoundedSemaphore(2)
        self.gate = Gateway(config.max_streams)
        # An interrupted/restarted controller must not reuse a stale SSH allow-list.
        publish_keys(self.c.keys, [])
        self.store = Store(config.db, config.start, config.end)
        self.relay = Relay(config.relay, config.max_streams) if config.relay else None
        self.control = PhoneControl(config.control) if config.control else None
        self.native = None
        self.public_adb = None
        self.managed = None
        self.devices = dict(config.devices)
        self.paused_devices = frozenset()
        self.monitor = None
        self.fault = False
        try:
            if config.managed:
                self.managed = ManagedPhones(config.managed, config.db.parent / "managed-phones", reserved=config.devices)
                self.store.seed_device_pauses(r["id"] for r in self.managed.cards() if not r["enabled"])
            if config.native:
                self.native = NativeEndpoint(config.native, config.devices[config.native.device].port)
            if config.public_adb:
                self.public_adb = PublicADB(config.public_adb, config.max_streams, self.discover_native)
            self.reconcile()
        except Exception:
            if self.managed:
                self.managed.close()
            if self.native:
                self.native.close()
            if self.public_adb:
                self.public_adb.close()
            if self.relay:
                self.relay.close()
            raise
        self.monitor = DeviceMonitor(self.devices, self.store)
        self.monitor.start()
        if self.managed:
            self.managed.start()

    def login(self, candidate, *, private=False):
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
            return (self.private_sessions if private else self.sessions).open()
        return None

    def reconcile(self):
        with self.lock:
            settings = self.store.device_settings()
            retired = self.store.retired_devices()
            discovered = {**{k: d for k, d in self.c.devices.items() if k not in retired},
                          **(self.managed.inventory() if self.managed else {})}
            self.paused_devices = frozenset(ident for ident in discovered if settings.get(ident, (None, False))[1])
            self.devices = {ident: replace(device, label=settings[ident][0])
                            if ident in settings and settings[ident][0] else device
                            for ident, device in discovered.items()}
            if self.monitor:
                self.monitor.update_devices(self.devices)
            settings = self.store.settings()
            enabled = settings["enabled"]
            if not enabled:
                self.controls_enabled(False)
            approved = self.store.grants("approved") if enabled else []
            rows = [r for r in approved if r["fingerprint"].startswith("TLS-SHA256:" if self.relay else "SHA256:")]
            wanted = {r["id"]: (r["port"], self.devices[r["device"]].port)
                      for r in rows if r["device"] in self.devices and r["device"] not in self.paused_devices
                      and self.c.start <= r["port"] <= self.c.end}
            if self.native and self.c.native.device not in self.available_devices():
                self.native.set_enabled(False)
            if self.control:
                self.control.set_blocked(self.paused_devices)
            usable = self.gate.replace(wanted)
            try:
                if self.managed:
                    self.managed.sync_access(self.paused_devices)
                if self.public_adb:
                    self.public_adb.replace(self.public_ports() if enabled else {}, self.devices,
                                            [r for r in approved if r["fingerprint"].startswith("ADB-SHA256:")],
                                            discovery=enabled and settings["intake"])
                active = [r for r in rows if r["id"] in usable]
                if self.relay:
                    self.relay.replace(active)
                else:
                    publish_keys(self.c.keys, active)
                self.fault = False
                self.controls_enabled(enabled)
            except (OSError, sqlite3.Error):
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
            self.native.set_enabled(enabled and self.c.native.device in self.available_devices())
        if self.public_adb and not enabled:
            self.public_adb.close()

    def available_devices(self):
        return self.devices.keys() - self.paused_devices

    def fixed_public_ports(self):
        cfg = self.c.public_adb
        if not cfg:
            return {}
        ports = dict(cfg.ports)
        if cfg.bridge_start is not None and self.c.managed:
            ports.update({k: cfg.bridge_start + d.bridge.port - self.c.managed.frp_start
                          for k, d in self.devices.items() if d.bridge})
        return ports

    def public_adb_switches(self):
        cfg = self.c.public_adb
        if not cfg:
            return {}
        fixed = self.fixed_public_ports()
        saved = self.store.public_adb_devices()
        return {k: saved.get(k, (None, k in fixed))[1]
                for k in self.devices if k in fixed or cfg.device_ports}

    def public_ports(self):
        if not self.c.public_adb:
            return {}
        cfg = self.c.public_adb
        available = self.available_devices()
        saved = self.store.public_adb_devices()
        ports = {k: p for k, p in self.fixed_public_ports().items()
                 if k in available and saved.get(k, (None, True))[1]}
        if cfg.device_ports:
            start, end = cfg.device_ports
            ports.update({k: p for k, (p, enabled) in saved.items()
                          if k in available and k not in cfg.ports and enabled and p is not None and start <= p <= end})
        return ports

    def discover_native(self, ident, key, fp, source):
        if not self.native_requests.allow(source, 12, 60):
            return
        with self.lock:
            if self.fault or ident not in self.public_ports():
                return
            try:
                self.store.discover_native(ident, key, fp, source)
            except (PolicyError, sqlite3.Error):
                logging.debug("Automatic ADB request was not recorded for %s", ident)

    def connection_status(self):
        counts, errors = self.gate.snapshot()
        if self.public_adb:
            native_counts, native_errors = self.public_adb.snapshot()
            counts.update(native_counts)
            return counts, set(errors) | native_errors
        return counts, set(errors)

    def apply(self, args, source):
        with self.lock:
            native = args.get("method", "relay") == "native"
            if args.get("method", "relay") not in {"native", "relay"}:
                raise PolicyError("未知接入方式")
            token, scope = args.get("invite", "").strip(), args.get("scope", "").strip()
            target = args.get("device", "").strip()
            if not target and not token and not scope:
                raise PolicyError("请选择要连接的手机")
            return self.store.apply(token, args.get("name", ""), args.get("key", ""),
                                    tls=self.relay is not None, self_service_device=target or None, scope=scope,
                                    choices=self.devices, native=native, native_devices=self.public_ports(), source=source)

    def device_status(self):
        health = self.monitor.snapshot()
        for ident in self.paused_devices:
            health[ident] = {**health.get(ident, {"last_seen": None}), "state": "paused"}
        return health

    def refresh_device_status(self, ident):
        if ident not in self.devices:
            raise PolicyError("未知设备")
        if ident in self.paused_devices:
            return self.device_status()[ident]
        try:
            info = self.monitor.refresh(ident)
        except TimeoutError:
            raise PolicyError("状态检测正忙，请稍后重试") from None
        if not info or ident not in self.devices:
            raise PolicyError("设备状态已变化，请刷新页面")
        if ident in self.paused_devices:
            info["state"] = "paused"
        return info

    def manage_device(self, action, args):
        profile = None
        ident = args.get("id", "")
        if action == "device-add":
            if not self.managed:
                raise PolicyError("当前部署未启用创建桥接配置")
            label = args.get("label", "").strip()
            if any(d.label.casefold() == label.casefold() for d in self.devices.values()):
                raise PolicyError("此名称已存在；同一台手机请使用它原来的配置")
            ident, profile = self.managed.add(label)
        else:
            device = self.devices.get(ident)
            if not device:
                raise PolicyError("未知设备")
            if action in {"device-pause", "device-resume"}:
                self.store.pause_device(ident, action == "device-pause")
            elif action == "device-public-adb":
                cfg = self.c.public_adb
                value = args.get("value")
                fixed = ident in self.fixed_public_ports()
                if not cfg or not (fixed or cfg.device_ports) or value not in {"0", "1"}:
                    raise PolicyError("当前设备无法设置公网 ADB")
                if value == "1" and ident in self.paused_devices:
                    raise PolicyError("请先恢复这台手机的远程访问")
                self.store.set_public_adb(ident, value == "1", fixed=fixed, pool=cfg.device_ports)
                self.reconcile()
                if value == "1" and self.public_adb and ident in self.public_adb.errors:
                    self.store.set_public_adb(ident, False, fixed=fixed, pool=cfg.device_ports)
                    self.reconcile()
                    raise PolicyError("公网端口无法监听，入口仍关闭，请检查是否被其他服务占用")
                return None
            elif action == "device-rename":
                self.store.rename_device(ident, args.get("label", ""))
            elif action == "device-profile":
                if not device.bridge or not self.managed:
                    raise PolicyError("这台设备没有 APK 票据")
                profile = self.managed.existing_profile(ident)
                self.store.event("device-profile", ident)
                return {"device": ident, "profile": profile}
            elif action == "device-rotate":
                if not device.bridge or not self.managed:
                    raise PolicyError("此连接由部署配置维护")
                profile = self.managed.update(ident, "rotate")
            elif action == "device-remove":
                if ident not in self.paused_devices:
                    raise PolicyError("先暂停，再移除设备")
                if device.bridge and self.managed:
                    self.managed.update(ident, "remove")
                self.store.retire_device(ident, configured=not device.bridge)
            elif action == "device-ai-certificate":
                if not self.relay or not self.store.settings()["intake"] or ident in self.paused_devices:
                    raise PolicyError("请启用证书中继及接受新申请，并确认设备未暂停")
                return {"link": self.store.device_link(ident), "label": device.label, "ai_certificate": True}
            elif action in {"device-link", "device-link-renew"}:
                return {"link": self.store.device_link(ident, renew=action == "device-link-renew"), "label": device.label}
            else:
                raise PolicyError("未知设备操作")
        if action in {"device-add", "device-rotate", "device-remove"}:
            self.store.event(action, ident)
        self.reconcile()
        return {"device": ident, "profile": profile} if profile else None

    def mutate(self, action, args):
        with self.lock:
            if isinstance(action, str) and action.startswith("device-"):
                return self.manage_device(action, args)
            if action in {"enabled", "intake"}:
                if args.get("value") not in {"0", "1"}:
                    raise PolicyError("开关参数无效")
                self.store.toggle(action, args["value"] == "1")
            elif action in {"approved", "rejected", "revoked", "grant-alias"}:
                try:
                    ident = int(args.get("id", ""))
                    if not 1 <= ident < 2 ** 63:
                        raise ValueError()
                except ValueError:
                    raise PolicyError("无效申请") from None
                if action == "grant-alias":
                    self.store.set_grant_alias(ident, args.get("alias"))
                    return None  # Display-only; do not rebuild live access routes.
                self.store.grant(ident, action, device=args.get("device", ""), choices=self.devices,
                                 native_devices=self.public_ports())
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
            if self.public_adb:
                self.public_adb.close()
            self.gate.close()
            if self.relay:
                self.relay.close()
            if self.managed:
                self.managed.close()
            with suppress(OSError):
                publish_keys(self.c.keys, [])
        self.monitor.close()
