from dataclasses import dataclass
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
from ipaddress import IPv4Address, IPv4Network


@dataclass(frozen=True)
class Device:
    id: str
    label: str
    port: int
    transport: str = "legacy"


@dataclass(frozen=True)
class RelayConfig:
    bind: str
    host: str
    port: int
    cert: Path
    key: Path


@dataclass(frozen=True)
class ControlConfig:
    adb: Path
    adb_key: Path
    adb_port: int


@dataclass(frozen=True)
class NativeConfig:
    bind: str
    port: int
    device: str
    source: IPv4Network


@dataclass(frozen=True)
class ManagedConfig:
    host: str
    bind: str
    frp_start: int
    visitor_start: int
    max_devices: int
    frps: Path
    frpc: Path
    cert: Path
    key: Path
    ca: Path


@dataclass(frozen=True)
class Config:
    db: Path
    keys: Path
    port: int
    start: int
    end: int
    origin: str
    digest: str
    ssh_host: str
    ssh_port: int
    ssh_user: str
    devices: dict
    insecure_local: bool
    max_streams: int = 48
    relay: RelayConfig | None = None
    self_service_device: str | None = None
    allow_insecure_public_http: bool = False
    control: ControlConfig | None = None
    native: NativeConfig | None = None
    managed: ManagedConfig | None = None

    @classmethod
    def load(cls, file):
        root = Path(file).resolve()
        raw = json.loads(root.read_text(encoding="utf-8-sig"))
        devices = {}
        for d in raw["devices"]:
            ident, label, port = d["id"], d["label"], int(d["backend_port"])
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", ident) or ident in devices:
                raise ValueError("Device ID must be unique and use lowercase letters, digits or hyphens")
            if not isinstance(label, str) or not 1 <= len(label) <= 64:
                raise ValueError("Device label must be 1–64 characters")
            if not 1024 <= port <= 65535 or any(x.port == port for x in devices.values()):
                raise ValueError("Every backend port must be unique and non-privileged")
            transport = d.get("transport", "legacy")
            if transport not in {"legacy", "native-tls"}:
                raise ValueError("Unknown Android ADB transport")
            devices[ident] = Device(ident, label, port, transport)
        if not devices:
            raise ValueError("Configure at least one loopback FRP visitor")
        start, end = (int(x) for x in raw.get("grant_ports", [25000, 44999]))
        web = int(raw.get("web_port", 8780))
        if not 1024 <= start <= end <= 65535 or not 1024 <= web <= 65535:
            raise ValueError("Invalid web port or grant range")
        backends = {d.port for d in devices.values()}
        if web in backends or any(start <= p <= end for p in backends | {web}):
            raise ValueError("Web, FRP visitor and grant ports must not overlap")
        origin = raw["public_origin"].rstrip("/")
        u = urlsplit(origin)
        local = raw.get("insecure_local", False) is True
        public_http = raw.get("allow_insecure_public_http", False) is True
        if not u.hostname or u.path or u.query or u.fragment or u.username is not None:
            raise ValueError("public_origin must contain only a scheme and host")
        localhost = u.hostname in ("localhost", "127.0.0.1")
        if not ((u.scheme == "https" and not local and not public_http)
                or (u.scheme == "http" and local and localhost and not public_http)
                or (u.scheme == "http" and public_http and not localhost and not local)):
            raise ValueError("Use HTTPS, or explicitly select HTTP with exactly one matching insecure mode")
        relay = None
        if options := raw.get("tls_relay"):
            relay = RelayConfig(options.get("bind", "0.0.0.0"), options["host"], int(options.get("port", 7443)),
                                (root.parent / options["cert"]).resolve(), (root.parent / options["key"]).resolve())
            if (relay.bind not in {"0.0.0.0", "127.0.0.1"}
                    or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,251}", relay.host)
                    or not 1024 <= relay.port <= 65535 or relay.port in backends | {web}
                    or start <= relay.port <= end):
                raise ValueError("Invalid TLS relay address or overlapping port")
        host, user = raw.get("ssh_host", "localhost" if relay else ""), raw.get("ssh_user", "droidlink")
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,251}", host) or not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", user):
            raise ValueError("Invalid SSH hostname or service account")
        ssh_port = int(raw.get("ssh_port", 22))
        max_streams = int(raw.get("max_streams", 48))
        if not 1 <= ssh_port <= 65535 or not 1 <= max_streams <= 128:
            raise ValueError("Invalid SSH port or stream limit")
        digest = raw["admin_password_hash"]
        if not re.fullmatch(r"scrypt\$[0-9a-f]{32}\$[0-9a-f]{64}", digest):
            raise ValueError("Generate admin_password_hash with 'python -m droidlatch hash-password'")
        self_service = raw.get("self_service_device")
        if self_service is not None and (not isinstance(self_service, str) or self_service not in devices or not relay):
            raise ValueError("self_service_device must name a configured device in TLS relay mode")
        control = None
        if options := raw.get("phone_control"):
            if public_http:
                raise ValueError("Phone control requires HTTPS or the private HTTP origin")
            control = ControlConfig((root.parent / options["adb"]).resolve(), (root.parent / options["adb_key"]).resolve(),
                                    int(options.get("adb_server_port", 15037)))
            if not 1024 <= control.adb_port <= 65535 or control.adb_port in {5037, web, *backends} or start <= control.adb_port <= end:
                raise ValueError("Use a dedicated loopback ADB server port")
            if relay and control.adb_port == relay.port:
                raise ValueError("The ADB server overlaps the relay port")
        native = None
        if options := raw.get("native_adb"):
            addr = IPv4Address(options["bind"])
            source = IPv4Network(options["source_subnet"])
            private = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8")))
            if not any(addr in lan and source.subnet_of(lan) for lan in private) or source.prefixlen < 24:
                raise ValueError("Native ADB must bind to a trusted private interface and allow a /24 or smaller private source subnet")
            port, target = int(options["port"]), options["device"]
            if (target not in devices or devices[target].transport != "native-tls" or
                    not 1024 <= port <= 65535 or port in {5555, 5037, web, *backends} or start <= port <= end or
                    (relay and port == relay.port) or (control and port == control.adb_port)):
                raise ValueError("Native ingress requires a configured TLS-only backend and a non-overlapping port")
            native = NativeConfig(str(addr), port, target, source)
        managed = None
        if options := raw.get("managed_devices"):
            if not relay:
                raise ValueError("Managed phones require the TLS visitor relay profile")
            managed = ManagedConfig(
                options["host"], options.get("bind", "0.0.0.0"), int(options.get("frp_start", 20100)),
                int(options.get("visitor_start", 15800)),
                int(options.get("max_devices", 4)),
                *((root.parent / options[which]).resolve() for which in ("frps", "frpc", "cert", "key", "ca")),
            )
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,251}", managed.host) or managed.bind not in ("127.0.0.1", "0.0.0.0"):
                raise ValueError("Invalid managed phone host or bind address")
            if not 1 <= managed.max_devices <= 8:
                raise ValueError("Managed phone slots must be between 1 and 8")
            ports = [*range(managed.frp_start, managed.frp_start + managed.max_devices),
                     *range(managed.visitor_start, managed.visitor_start + 2 * managed.max_devices)]
            try:
                origin_port = u.port or (443 if u.scheme == "https" else 80)
            except ValueError as error:
                raise ValueError("Invalid public origin port") from error
            taken = {web, relay.port, origin_port, 5037, 5555, 7000, *backends}
            if control:
                taken.add(control.adb_port)
            if native:
                taken.add(native.port)
            if len(ports) != len(set(ports)) or any(not 1024 <= p <= 65535 or p in taken or start <= p <= end for p in ports):
                raise ValueError("Managed phone ports must be distinct from existing ports and the grant range")
        return cls((root.parent / raw["database"]).resolve(), (root.parent / raw["keys_file"]).resolve(),
                   web, start, end, origin, digest, host, ssh_port, user, devices, local, max_streams, relay,
                   self_service, public_http, control, native, managed)
