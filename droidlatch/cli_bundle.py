"""Build and load an optional, operator-provided public visitor CLI bundle."""
import argparse
import hashlib
import io
from pathlib import Path
import re
import ssl
from zipfile import BadZipFile, ZipFile, ZipInfo, ZIP_DEFLATED

MAX_BUNDLE = 256 * 1024
ENTRIES = {"droidlatch-cli.pyz", "server-ca.crt", "README.txt"}
MODULES = ("__init__", "certcli", "gateway", "relay", "store")
APP_ENTRIES = {"__main__.py", "LICENSE", *(f"droidlatch/{name}.py" for name in MODULES)}
LAUNCHER = '''import argparse
import sys
from droidlatch import certcli

parser = argparse.ArgumentParser(prog="droidlatch-cli")
certcli.register(parser.add_subparsers(dest="mode", required=True))
try:
    sys.exit(certcli.execute(parser.parse_args()))
except (OSError, ValueError) as exc:
    parser.exit(1, f"DroidLatch: {exc}\\n")
'''
GUIDE = "Requires Python 3.11+ and official Android Platform-Tools. Run python droidlatch-cli.pyz --help.\n"


def public_ca(pem):
    if len(pem) > 16000 or not re.fullmatch(
        rb"(?:\s*-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\r\n]+-----END CERTIFICATE-----)+\s*", pem
    ):
        raise ValueError("Only public PEM certificates may be bundled")
    ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=pem.decode("ascii"))
    return pem


def archive(files):
    buf = io.BytesIO()
    with ZipFile(buf, "w") as z:
        for name, body in sorted(files.items()):
            z.writestr(ZipInfo(name), body, compress_type=ZIP_DEFLATED)
    return buf.getvalue()


def build(root, ca):
    app = {name: (root / name).read_bytes() for name in APP_ENTRIES - {"__main__.py"}}
    app["__main__.py"] = LAUNCHER.encode()
    return archive({"droidlatch-cli.pyz": archive(app), "server-ca.crt": public_ca(ca), "README.txt": GUIDE.encode()})


def bounded_read(z, names):
    entries = z.infolist()
    if len(entries) != len(names) or {e.filename for e in entries} != names:
        raise ValueError("Unexpected CLI ZIP files")
    if sum(e.file_size for e in entries) > MAX_BUNDLE:
        raise ValueError("CLI ZIP contents too large")
    return {e.filename: z.read(e) for e in entries}


class Bundle:
    def __init__(self, file):
        with Path(file).open("rb") as stream:
            self.data = stream.read(MAX_BUNDLE + 1)
        if len(self.data) > MAX_BUNDLE:
            raise ValueError("CLI ZIP too large")
        try:
            with ZipFile(io.BytesIO(self.data)) as z:
                entries = bounded_read(z, ENTRIES)
            public_ca(entries["server-ca.crt"])
            with ZipFile(io.BytesIO(entries["droidlatch-cli.pyz"])) as app:
                bounded_read(app, APP_ENTRIES)
        except (BadZipFile, RuntimeError) as exc:
            raise ValueError("Invalid CLI ZIP") from exc
        self.sha256 = hashlib.sha256(self.data).hexdigest()
        self.path = f"/downloads/droidlatch-cli-{self.sha256[:12]}.zip"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ca", type=Path, required=True, help="public CA PEM for the TLS relay, not a private key")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    with args.ca.open("rb") as ca:
        data = build(root, ca.read(16001))
    args.out.write_bytes(data)
    print(hashlib.sha256(data).hexdigest())


if __name__ == "__main__":
    main()
