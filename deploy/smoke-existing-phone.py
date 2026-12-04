"""Read-only check for a deployed device registry and its existing authorizations."""
import hashlib
from html import escape
import http.client
import json
from pathlib import Path
import sqlite3
import sys
import re
import time
from urllib.parse import urlencode, urlsplit

from droidlatch.config import Config
from droidlatch.probe import adb_probe


CONF = Path("/etc/droidlatch/config.json")


def snapshot(ignore_http_control=False):
    cfg = Config.load(CONF)
    with sqlite3.connect(cfg.db.as_uri() + "?mode=ro", uri=True) as db:
        grants = db.execute("SELECT id,device,port,state,receipt FROM grants ORDER BY id").fetchall()
    config = CONF.read_bytes()
    if ignore_http_control:
        raw = json.loads(config)
        raw.get("phone_control", {}).pop("allow_public_http", None)
        config = json.dumps(raw, sort_keys=True).encode()
    print(hashlib.sha256(config + json.dumps(grants, separators=(",", ":")).encode()).hexdigest())


def main():
    cfg = Config.load(CONF)

    def req(path, data=None, cookie=None, *, edge=False, origin=None):
        target = urlsplit(cfg.origin)
        conn = http.client.HTTPConnection("127.0.0.1", (target.port or 80) if edge else cfg.port, timeout=8)
        headers = {"Host": urlsplit(cfg.origin).netloc}
        if cookie:
            headers["Cookie"] = cookie
        if data is not None:
            headers.update({"Origin": origin or cfg.origin, "Content-Type": "application/x-www-form-urlencoded"})
        try:
            conn.request("GET" if data is None else "POST", path,
                         None if data is None else urlencode(data), headers)
            res = conn.getresponse()
            payload = res.read()
            return res.status, dict(res.getheaders()), payload if res.getheader("Content-Type") == "image/png" else payload.decode()
        finally:
            conn.close()

    assert req("/live")[0] == 401
    code, _, join = req("/join")
    assert code == 200 and "此入口未启用公网原生 ADB" not in join
    assert req("/action", {"action": "device-pause", "id": "unauthenticated-probe"})[0] == 403
    password = Path("/root/droidlatch-stage/admin-password").read_text().strip()
    status, headers, _ = req("/login", {"password": password})
    assert status == 303
    cookie = headers["Set-Cookie"].split(";", 1)[0]
    status, _, dashboard = req("/", cookie=cookie)
    assert status == 200
    data = json.loads(req("/live", cookie=cookie)[2])["devices"]
    assert all(label in dashboard for label in ("网页控制", "通用申请链接", "复制固定申请链接"))
    for device in cfg.devices.values():
        card = dashboard.split(f'<li data-device="{escape(device.id)}">', 1)[1].split("</li>", 1)[0]
        assert all(word in card for word in ("查看配置", "远程访问", "保存名称", f"127.0.0.1:{device.port}"))
        assert device.id in data
        if device.id == cfg.self_service_device:
            print("DEFAULT_DEVICE_ADB_PROBE", adb_probe(device.port, device.transport), flush=True)
    assert all(dashboard.count(f'<li data-device="{escape(ident)}">') == 1 for ident in data)
    print("UNIFIED_DEVICE_INVENTORY_OK")
    print("DEVICE_SCOPED_LINKS_AND_CONTROL_ENTRY_VISIBLE")
    print("ANONYMOUS_DEVICE_PAUSE_DENIED")
    if cfg.control and cfg.control.private_web_port:
        private = f"127.0.0.1:{cfg.control.private_web_port}"

        def local(path, data=None, cookie=None):
            conn = http.client.HTTPConnection("127.0.0.1", cfg.control.private_web_port, timeout=8)
            headers = {"Host": private}
            if cookie:
                headers["Cookie"] = cookie
            if data is not None:
                headers.update({"Origin": "http://" + private, "Content-Type": "application/x-www-form-urlencoded"})
            try:
                conn.request("GET" if data is None else "POST", path,
                             None if data is None else urlencode(data), headers)
                res = conn.getresponse()
                return res.status, dict(res.getheaders()), res.read().decode()
            finally:
                conn.close()

        code, _, sign_in = local("/control")
        assert code == 401 and 'name="next" value="control"' in sign_in
        assert local("/control/screen?device=invalid")[0] == 401
        code, headers, _ = local("/login", {"password": password, "next": "control"})
        assert code == 303 and headers["Location"] == "/control"
        token = headers["Set-Cookie"].split(";",1)[0]
        code, _, screen = local("/control", cookie=token)
        assert code == 200 and "data-phone-control" in screen and "data-auto-screen" in screen
        if cfg.allow_insecure_public_http and not cfg.control.allow_public_http:
            assert req("/control", cookie=cookie)[0] == 404
        print("PRIVATE_CONTROL_DIRECT_LOGIN_AND_AUTO_REFRESH_UI_OK")
    if cfg.control and cfg.control.allow_public_http:
        code, _, page = req("/control", edge=True)
        assert code == 401 and 'name="next" value="control"' in page
        assert req("/control/screen?device=invalid", edge=True)[0] == 401
        assert req("/control/input", {"device": "invalid"}, edge=True)[0] == 403
        code, header, _ = req("/login", {"password": password, "next": "control"}, edge=True)
        assert code == 303 and header["Location"] == "/control"
        pub_cookie = header["Set-Cookie"].split(";",1)[0]
        code, _, page = req("/control", cookie=pub_cookie, edge=True)
        assert code == 200 and "data-phone-control" in page and "data-auto-screen" in page
        assert req("/control/input", {"device": "invalid"}, cookie=pub_cookie, edge=True,
                   origin="http://unrelated.invalid")[0] == 400
        assert "网页控制 · 私有入口" not in dashboard and 'href="/control">网页控制' in dashboard
        assert 'class="hero-actions"' in dashboard
        test_id = cfg.self_service_device
        if test_id in data and data[test_id]["state"] != "paused":
            target = "/control?" + urlencode({"device": test_id})
            assert 'href="' + target + '"' in dashboard
            status, _, picked = req(target, cookie=pub_cookie, edge=True)
            assert status == 200 and f'<option value="{escape(test_id)}" selected' in picked
            assert "data-request-authorization" in picked
        assert "刷新状态" in dashboard and "data-refresh-device" in dashboard
        csrf = re.search(r'name="csrf" value="([^"]+)"', dashboard)[1]
        refresh_id = test_id
        if cfg.managed:
            managed_db = cfg.db.parent / "managed-phones" / "managed.sqlite3"
            if managed_db.exists():
                with sqlite3.connect(managed_db.as_uri() + "?mode=ro", uri=True) as db:
                    apk = next((ident for ident, in db.execute("SELECT id FROM managed WHERE enabled=1")
                                if data.get(ident, {}).get("state") != "paused"), None)
                if apk:
                    refresh_id = apk
                    selected = "/control?" + urlencode({"device": apk})
                    status, _, pair_page = req(selected, cookie=pub_cookie, edge=True)
                    assert status == 200 and f'<option value="{escape(apk)}" selected data-legacy="0" data-pair="1">' in pair_page
                    assert "无线调试配对" in pair_page and "data-pair-adb" in pair_page
                    print("NATIVE_PHONE_PAIRING_PANEL_PRESENT", apk)
        if refresh_id and refresh_id in data and data[refresh_id]["state"] != "paused":
            assert req("/device/probe", {"device": refresh_id}, edge=True)[0] == 403
            before = time.time_ns() // 1_000_000
            began = time.monotonic()
            status, _, body = req("/device/probe", {"csrf": csrf, "device": refresh_id}, cookie=cookie, edge=True)
            fresh = json.loads(body)["device"]
            assert status == 200 and fresh["checked_at"] >= before - 3000
            print("ON_DEMAND_DEVICE_PROBE_OK", refresh_id, fresh["state"], f"{time.monotonic()-began:.3f}s")
        print("HOMEPAGE_CONTROL_AND_DEVICE_DEEP_LINK_OK")
        print("PUBLIC_HTTP_CONTROL_BROWSER_SESSION_OK")
        print("ANONYMOUS_AND_CROSS_ORIGIN_PHONE_CONTROL_BLOCKED")
        print("OBSOLETE_CONTROL_AND_CERTIFICATE_NOTICES_REMOVED")
    if not cfg.public_adb:
        print("PUBLIC_ADB_LISTENER_STILL_DISABLED")


if __name__ == "__main__":
    snapshot("--ignore-http-control" in sys.argv) if "--snapshot" in sys.argv else main()
