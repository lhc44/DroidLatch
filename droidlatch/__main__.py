import argparse
from getpass import getpass
import logging
import os
from pathlib import Path
import signal
import sys
import threading

from . import certcli
from .config import Config
from .gateway import get_key_lines
from .relay import Relay, run_client
from .managed import check_prerequisites
from .service import Service, password_hash
from .public_adb import PublicADB
from .store import tls_certificate
from .web import Web


def main():
    parser = argparse.ArgumentParser(prog="droidlatch")
    subs = parser.add_subparsers(dest="mode", required=True)
    for name in ("serve", "check-config"):
        p = subs.add_parser(name)
        p.add_argument("--config", required=True)
    p = subs.add_parser("ssh-keys")
    p.add_argument("--file", required=True, type=Path)
    p.add_argument("--fingerprint", required=True)
    p = subs.add_parser("relay-client")
    for name in ("host", "cert", "key", "ca"):
        p.add_argument(f"--{name}", required=True)
    p.add_argument("--grant", required=True, type=int)
    p.add_argument("--port", default=7443, type=int)
    p.add_argument("--local-port", default=15555, type=int)
    p = subs.add_parser("cert-fingerprint")
    p.add_argument("file", type=Path)
    subs.add_parser("hash-password")
    certcli.register(subs)
    args = parser.parse_args()
    if args.mode.startswith("cert-"):
        sys.exit(certcli.execute(args))
    if args.mode == "hash-password":
        value = getpass("新管理员口令（至少 14 字符）：")
        if not 14 <= len(value) <= 256 or value != getpass("再次输入："):
            parser.error("口令长度不符或两次不一致")
        print(password_hash(value))
    elif args.mode == "ssh-keys":
        for line in get_key_lines(args.file, args.fingerprint):
            print(line)
    elif args.mode == "check-config":
        c = Config.load(args.config)
        if c.relay:
            Relay.validate(c.relay)
        if c.managed:
            check_prerequisites(c.managed)
        if c.public_adb:
            PublicADB(c.public_adb, c.max_streams).close()
        print(f"Config OK: {len(c.devices)} devices; web loopback port {c.port}")
    elif args.mode == "relay-client":
        try:
            run_client(args.host, args.port, args.grant, args.local_port, args.cert, args.key, args.ca)
        except KeyboardInterrupt:
            pass
    elif args.mode == "cert-fingerprint":
        print(tls_certificate(args.file.read_text(encoding="ascii"))[1])
    else:
        os.umask(0o027)
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
        config = Config.load(args.config)
        service = Service(config)
        web = None
        private = None
        private_thread = None

        def close(_signum, _frame):
            raise KeyboardInterrupt

        signal.signal(signal.SIGTERM, close)
        try:
            web = Web(service)
            if config.control and config.control.private_web_port:
                private = Web(service, private=True)
                private_thread = threading.Thread(target=private.serve_forever, daemon=True)
                private_thread.start()
                logging.info("Private DroidLatch administration on 127.0.0.1:%d", private.server_port)
            logging.info("DroidLatch serving on 127.0.0.1:%d", config.port)
            web.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            if private_thread:
                private.shutdown()
                private_thread.join(1)
            if private:
                private.server_close()
            service.close()
            if web:
                web.server_close()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as e:
        print(f"DroidLatch: {e}", file=sys.stderr)
        sys.exit(1)
