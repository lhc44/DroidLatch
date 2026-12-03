from dataclasses import dataclass
import json
from pathlib import Path
import re
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Device:
    id: str
    label: str
    port: int


@dataclass(frozen=True)
class RelayConfig:
    bind: str
    host: str
    port: int
    cert: Path
    key: Path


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
            devices[ident] = Device(ident, label, port)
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
        return cls((root.parent / raw["database"]).resolve(), (root.parent / raw["keys_file"]).resolve(),
                   web, start, end, origin, digest, host, ssh_port, user, devices, local, max_streams, relay,
                   self_service, public_http)
