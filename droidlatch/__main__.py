import argparse
from getpass import getpass
import logging
import os
from pathlib import Path
import signal
import sys

from .config import Config
from .gateway import get_key_lines
from .service import Service, password_hash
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
    subs.add_parser("hash-password")
    args = parser.parse_args()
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
        print(f"Config OK: {len(c.devices)} devices; web loopback port {c.port}")
    else:
        os.umask(0o027)
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
        config = Config.load(args.config)
        service = Service(config)
        web = None

        def close(_signum, _frame):
            raise KeyboardInterrupt

        signal.signal(signal.SIGTERM, close)
        try:
            web = Web(service)
            logging.info("DroidLatch serving on 127.0.0.1:%d", config.port)
            web.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            service.close()
            if web:
                web.server_close()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as e:
        print(f"DroidLatch: {e}", file=sys.stderr)
        sys.exit(1)
