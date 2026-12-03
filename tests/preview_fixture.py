"""Local browser smoke fixture; never connects to a phone."""
from dataclasses import replace
from pathlib import Path
import tempfile

from droidlatch.config import Config, Device
from droidlatch.service import Service, password_hash
from droidlatch.web import Web
from tests.test_droidlatch import free_span, key


def main():
    with tempfile.TemporaryDirectory() as d:
        path = Path(d)
        p = free_span()
        cfg = Config(path / "db.sqlite", path / "keys.map", 0, p, p + 6, "http://127.0.0.1",
                     password_hash("fixture-password-not-for-use"), "latch.example.net", 22, "droidlink",
                     {"test": Device("test", "桌面测试机", p + 7)}, True)
        s = Service(cfg)
        s.mutate("intake", {"value": "1"})
        s.mutate("enabled", {"value": "1"})
        for seed, name in [(30, "晓宁的笔记本"), (31, "测试同事")]:
            invite = s.mutate("invite", {"device": "test"})
            receipt = s.store.apply(invite, name, key(seed))
            row = s.store.receipt(receipt)
            if seed == 30:
                s.mutate("approved", {"id": str(row["id"])})
        with Web(s) as web:
            s.c = replace(s.c, origin=f"http://127.0.0.1:{web.server_address[1]}")
            print(s.c.origin, flush=True)
            try:
                web.serve_forever()
            finally:
                s.close()


if __name__ == "__main__":
    main()
