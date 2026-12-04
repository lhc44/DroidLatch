from dataclasses import dataclass
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
from ipaddress import IPv4Address, IPv4Network


@dataclass(frozen=True)
class BridgeConnection:
    host: str
    port: int
    pair_port: int | None = None


@dataclass(frozen=True)
class Device:
    id: str
    label: str
    port: int
    transport: str = "legacy"
    bridge: BridgeConnection | None = None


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
    private_web_port: int | None = None
    allow_public_http: bool = False


@dataclass(frozen=True)
class PublicADBConfig:
    bind: str
    host: str
    cert: Path
    key: Path
    adb_key: Path
    ports: dict
    bridge_start: int | None = None
    device_ports: tuple[int, int] | None = None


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
    public_adb: PublicADBConfig | None = None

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
            private_web_port = int(options["private_web_port"]) if "private_web_port" in options else None
            allow_control_http = options.get("allow_public_http", False)
            if not isinstance(allow_control_http, bool) or (allow_control_http and not public_http):
                raise ValueError("Public HTTP control opt-in requires an explicitly enabled public HTTP origin")
            if public_http and private_web_port is None and not allow_control_http:
                raise ValueError("Phone control requires HTTPS or the private HTTP origin")
            control = ControlConfig((root.parent / options["adb"]).resolve(), (root.parent / options["adb_key"]).resolve(),
                                    int(options.get("adb_server_port", 15037)), private_web_port, allow_control_http)
            if not 1024 <= control.adb_port <= 65535 or control.adb_port in {5037, web, *backends} or start <= control.adb_port <= end:
                raise ValueError("Use a dedicated loopback ADB server port")
            if relay and control.adb_port == relay.port:
                raise ValueError("The ADB server overlaps the relay port")
            if private_web_port is not None and (not 1024 <= private_web_port <= 65535
                    or private_web_port in {web, 5037, 5555, control.adb_port, *backends}
                    or (relay and private_web_port == relay.port) or start <= private_web_port <= end
                    or private_web_port == u.port):
                raise ValueError("Private admin listener must use a separate loopback port")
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
                    (relay and port == relay.port) or (control and port in {control.adb_port, control.private_web_port})):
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
                taken.update((control.adb_port, control.private_web_port))
            if native:
                taken.add(native.port)
            if len(ports) != len(set(ports)) or any(not 1024 <= p <= 65535 or p in taken or start <= p <= end for p in ports):
                raise ValueError("Managed phone ports must be distinct from existing ports and the grant range")
        if not devices and not managed:
            raise ValueError("Configure at least one loopback visitor or enable managed bridges")
        public_adb = None
        if options := raw.get("public_adb"):
            if public_http and not (control and control.private_web_port):
                raise ValueError("Public ADB requires HTTPS administration or a separate private admin listener")
            ports = {ident: int(port) for ident, port in options.get("ports", {}).items()}
            bridge_start = int(options["bridge_start"]) if "bridge_start" in options else None
            device_ports = None
            if "device_ports" in options:
                pool = options["device_ports"]
                if (not isinstance(pool, list) or len(pool) != 2 or any(type(p) is not int for p in pool)
                        or not 0 <= pool[1] - pool[0] < 128 or bridge_start is not None):
                    raise ValueError("Public ADB device_ports needs a range of 1 to 128 ports and no automatic bridge slots")
                device_ports = tuple(pool)
            host, bind = options["host"], options.get("bind", "0.0.0.0")
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,251}", host) or bind not in {"0.0.0.0", "127.0.0.1"}:
                raise ValueError("Invalid public ADB listener address")
            if ports.keys() - devices.keys() or (bridge_start is not None and not managed):
                raise ValueError("Public ADB fixed ports must map to known devices or managed bridge slots")
            numbers = list(ports.values())
            if bridge_start is not None:
                numbers += list(range(bridge_start, bridge_start + managed.max_devices))
            if device_ports:
                numbers += list(range(device_ports[0], device_ports[1] + 1))
            reserved = {web, u.port, 5037, 5555, 7000, *backends}
            if relay:
                reserved.add(relay.port)
            if control:
                reserved.update((control.adb_port, control.private_web_port))
            if native:
                reserved.add(native.port)
            if managed:
                reserved.update(range(managed.frp_start, managed.frp_start + managed.max_devices))
                reserved.update(range(managed.visitor_start, managed.visitor_start + 2*managed.max_devices))
            if not numbers or len(numbers) != len(set(numbers)) or any(
                    not 1024 <= p <= 65535 or p in reserved or start <= p <= end for p in numbers):
                raise ValueError("Public ADB fixed ports must be distinct from all other services")
            public_adb = PublicADBConfig(bind, host, *((root.parent / options[k]).resolve()
                                                       for k in ("cert", "key", "adb_key")), ports, bridge_start, device_ports)
        return cls((root.parent / raw["database"]).resolve(), (root.parent / raw["keys_file"]).resolve(),
                   web, start, end, origin, digest, host, ssh_port, user, devices, local, max_streams, relay,
                   self_service, public_http, control, native, managed, public_adb)
