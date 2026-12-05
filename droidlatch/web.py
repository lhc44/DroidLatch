from datetime import datetime
from html import escape
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
import json
import logging
import os
import re
from pathlib import Path
import secrets
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit

from . import ai_prompts
from .cli_bundle import Bundle
from .store import PolicyError
from .scrcpy import LiveControlClosed, select_camera_facing, select_video_profile


ASSETS = Path(__file__).parent / "assets"
STATUSES = {"pending": "待审批", "approved": "长期授权", "rejected": "已拒绝", "revoked": "已撤销"}
AUDIT = {
    "grant-alias": "编辑访客别名",
    "requested": "收到申请", "approved": "同意长期访问", "revoked": "踢出并撤销",
    "rejected": "拒绝申请", "intake_on": "打开接收申请", "intake_off": "停止接收申请",
    "enabled_on": "打开远程访问", "enabled_off": "关闭远程访问", "invite_created": "创建邀请",
    "phone_input": "网页手机操作",
    "device-add": "添加设备", "device-rotate": "更换设备配置", "device-pause": "停用设备",
    "device-resume": "恢复设备", "device-remove": "删除设备", "device-rename": "修改手机名称",
    "device-link": "生成固定申请链接",
    "native-requested": "收到原生 ADB 连接申请",
}
e = lambda value: escape(str(value), quote=True)
DEVICE_STATES = {"unknown": "等待首次检查", "online": "ADB 可达", "offline": "ADB 不可达", "paused": "已暂停远程访问"}


def when(ts):
    return datetime.fromtimestamp(ts).astimezone().strftime("%m-%d %H:%M")


def hidden(key, value):
    return f'<input type="hidden" name="{e(key)}" value="{e(value)}">'


def page(title, body, admin=False):
    badge = '<span class="mark" aria-hidden="true"><b></b></span>'
    header = f'<a class="brand" href="{"/" if admin else "/join"}">{badge}DroidLatch</a>'
    menu = '<a href="/#requests">审批</a><a href="/#grants">授权</a><a href="/audit">记录</a>' if admin else ""
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <title>{e(title)} · DroidLatch</title><link rel="stylesheet" href="/assets/style.css?v=ui-7">
    <script src="/assets/ui.js?v=ui-4" defer></script></head>
    <body><header class="top">{header}<nav>{menu}</nav></header>
    <main class="{'dashboard' if admin else 'standalone'}">{body}</main>
    <footer>自托管 Android 访问网关 <span>·</span> DroidLatch</footer></body></html>"""


def notices(msg, error=False):
    return f'<p class="notice {"error" if error else ""}" role="{"alert" if error else "status"}">{e(msg)}</p>' if msg else ""


def button(action, csrf, label, *, ident=None, value=None, danger=False):
    warning = {"revoked": "撤销后此人的现有连接会立即断开，必须重新申请。",
               "device-pause": "只断开这台手机的远程连接，保留已授权访客。是否继续？",
               "device-rotate": "旧设备配置会作废。请只给原来的手机换配置；换手机请新增设备。",
               "device-remove": "会删除设备并作废它的访客授权。是否继续？"}.get(action)
    attrs = f' data-confirm="{e(warning)}"' if warning else ""
    values = hidden("action", action) + hidden("csrf", csrf)
    if ident is not None:
        values += hidden("id", ident)
    if value is not None:
        values += hidden("value", value)
    return f'<form class="inline" method="post" action="/action"{attrs}>{values}<button class="{"danger" if danger else "ghost"}">{e(label)}</button></form>'


def toggle(csrf, key, name, enabled, detail):
    warning = {"enabled": "关闭后所有正在进行的远程连接会立即断开，已批准名单会保留。是否继续？"}.get(key) if enabled else None
    attrs = f' data-confirm="{e(warning)}"' if warning else ""
    values = hidden("action", key) + hidden("csrf", csrf) + hidden("value", 0 if enabled else 1)
    state_text = "已开启" if enabled else "已关闭"
    pressed = "true" if enabled else "false"
    btn = (f'<form class="inline" method="post" action="/action"{attrs}>{values}'
           f'<button class="toggle-switch light-switch" role="switch" aria-pressed="{pressed}">{state_text}</button></form>')
    return f"""<section class="switch"><div><h3>{e(name)}</h3><p>{e(detail)}</p></div>
    <div class="switch-actions">{btn}</div></section>"""


class Web(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, service, *, private=False):
        self.s = service
        self.private = private
        self.cli_bundle = None
        if bundle_path := os.environ.get("DROIDLATCH_CLI_BUNDLE"):
            try:
                self.cli_bundle = Bundle(bundle_path)
            except (OSError, ValueError):
                logging.warning("Visitor CLI ZIP unavailable; check DROIDLATCH_CLI_BUNDLE")
        self.slots = threading.BoundedSemaphore(32)
        port = service.c.control.private_web_port if private else service.c.port
        super().__init__(("127.0.0.1", port), Handler)

    def get_request(self):
        request, peer = super().get_request()
        request.settimeout(8)
        return request, peer

    def process_request(self, request, address):
        if not self.slots.acquire(False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "DroidLatch"
    sys_version = ""

    @property
    def s(self):
        return self.server.s

    @property
    def origin(self):
        return f"http://127.0.0.1:{self.server.server_address[1]}" if self.server.private else self.s.c.origin

    @property
    def sessions(self):
        return self.s.private_sessions if self.server.private else self.s.sessions

    def private_host_ok(self):
        return not self.server.private or self.headers.get("Host") == urlsplit(self.origin).netloc

    def log_message(self, _fmt, *_args):
        # Never log invite/receipt values, passwords or request bodies.
        pass

    def send(self, body, status=200, kind="text/html; charset=utf-8", hdr=None, *, blob_media=False):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        media = "media-src 'self' blob:; " if blob_media else ""
        for k, v in {
            "Content-Type": kind, "Content-Length": str(len(data)), "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; "
                                       "img-src 'self' blob:; base-uri 'none'; frame-ancestors 'none'; form-action 'self'; " + media,
            "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
            "Referrer-Policy": "same-origin", "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
            "Connection": "close", **(hdr or {}),
        }.items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(data)
        except (OSError, TimeoutError):
            pass

    def fail(self, status, message):
        self.send(page("访问提示", '<section class="paper narrow"><h1>暂时无法完成</h1>' +
                       notices(message, True) + '<a href="/">返回控制台</a></section>'), status)

    def json(self, obj, status=200):
        self.send(json.dumps(obj), status, "application/json; charset=utf-8")

    def cookie(self, token, age=28800):
        insecure = self.server.private or self.s.c.insecure_local or self.s.c.allow_insecure_public_http
        secure = "" if insecure else "; Secure"
        name = "dl_private" if self.server.private else ("dl_session" if insecure else "__Host-dl")
        return f"{name}={token}; Path=/; Max-Age={age}; HttpOnly; SameSite=Strict{secure}"

    def session(self):
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
            insecure = self.s.c.insecure_local or self.s.c.allow_insecure_public_http
            name = "dl_private" if self.server.private else ("dl_session" if insecure else "__Host-dl")
            return cookie[name].value if name in cookie else ""
        except CookieError:
            return ""

    def source(self):
        # Production Caddy overwrites this header; direct service is loopback-only.
        candidate = self.client_address[0] if self.server.private else self.headers.get("X-DroidLatch-Client", self.client_address[0])
        try:
            return str(ip_address(candidate))
        except ValueError:
            return self.client_address[0]

    def rate(self, name, burst, window):
        return self.sessions.allow(name + ":" + self.source(), burst, window)

    def control_available(self):
        config = self.s.c.control
        return (self.s.control is not None and (self.server.private or not self.s.c.allow_insecure_public_http
                or (config is not None and config.allow_public_http))
                and self.headers.get("Host", "") == urlsplit(self.origin).netloc)

    def public_adb_settings_available(self):
        return (self.server.private or urlsplit(self.origin).scheme == "https"
                or (self.s.c.allow_insecure_public_http and os.environ.get("DROIDLATCH_DEV_HTTP_ADMIN") == "1"))

    def public_http_pairing(self):
        return (not self.server.private and self.s.c.allow_insecure_public_http
                and os.environ.get("DROIDLATCH_DEV_HTTP_ADMIN") == "1"
                and os.environ.get("DROIDLATCH_DEV_HTTP_PAIR") == "1")

    def pairing_available(self):
        return (self.control_available() and
                (self.server.private or urlsplit(self.origin).scheme == "https" or self.public_http_pairing()))

    def control_device(self, ident):
        if ident in self.s.paused_devices:
            raise PolicyError("这台手机已暂停远程访问")
        device = self.s.devices.get(ident)
        if not device:
            raise PolicyError("未知设备")
        return device

    def control_target(self, ident):
        return ident if ident in self.s.available_devices() else ""

    @staticmethod
    def control_url(ident=""):
        return "/control?" + urlencode({"device": ident}) if ident else "/control"

    def do_GET(self):
        if not self.private_host_ok():
            return self.fail(400, "私有控制台地址不匹配")
        path = self.path.partition("?")[0]
        if path.startswith("/downloads/"):
            bundle = self.server.cli_bundle
            if not bundle or path != bundle.path:
                return self.fail(404, "下载不存在")
            return self.send(bundle.data, kind="application/zip", hdr={
                "Content-Disposition": 'attachment; filename="DroidLatch-CLI.zip"',
            })
        if path == "/healthz":
            return self.json({"ok": not self.s.fault}, 503 if self.s.fault else 200)
        if path in ("/assets/style.css", "/assets/ui.js", "/assets/control.js"):
            file = ASSETS / path.rsplit("/", 1)[1]
            return self.send(file.read_bytes(), kind="text/css; charset=utf-8" if path.endswith(".css")
                             else "application/javascript; charset=utf-8")
        if path == "/join":
            try:
                query = parse_qs(self.path.partition("?")[2], max_num_fields=3)
                return self.join_form(scope=query.get("scope", [""])[0])
            except ValueError:
                return self.fail(400, "申请链接格式不正确")
        if path == "/receipt":
            return self.receipt_form()
        csrf = self.sessions.get(self.session())
        if path in (
            "/control", "/control/screen", "/control/status", "/control/video", "/control/video/presence",
            "/control/camera", "/control/camera/presence", "/control/mic", "/control/mic/presence",
        ):
            if not self.control_available():
                return self.fail(404, "当前入口未启用手机控制")
            if path == "/control":
                try:
                    query = parse_qs(self.path.partition("?")[2], max_num_fields=2)
                except ValueError:
                    return self.fail(400, "控制页参数不正确")
                device = self.control_target(query.get("device", [""])[0])
                if not csrf:
                    return self.login_form(status=401, control=True, control_device=device)
                return self.control_page(csrf, device)
            if not csrf:
                return self.json({"error": "请先登录控制台"}, 401)
            if path == "/control/status":
                if not self.rate("device-status", 24, 60):
                    return self.json({"error": "状态查询过于频繁，请稍后再试"}, 429)
                try:
                    query = parse_qs(self.path.partition("?")[2], max_num_fields=2)
                    device = self.control_device(query.get("device", [""])[0])
                    return self.json({"ok": True, "status": self.s.control.device_status_snapshot(device)})
                except PolicyError as error:
                    return self.json({"error": str(error)}, 400)
                except ValueError:
                    return self.json({"error": "状态参数错误"}, 400)
            if path == "/control/video":
                return self.control_video()
            if path == "/control/video/presence":
                return self.control_media_presence("video")
            if path == "/control/camera":
                return self.control_camera()
            if path == "/control/camera/presence":
                return self.control_media_presence("camera")
            if path == "/control/mic":
                return self.control_mic()
            if path == "/control/mic/presence":
                return self.control_media_presence("mic")
            if not self.rate("screen", 28, 60):
                return self.json({"error": "截图请求过于频繁"}, 429)
            try:
                query = parse_qs(self.path.partition("?")[2], max_num_fields=2)
                device = self.control_device(query.get("device", [""])[0])
                return self.send(self.s.control.screen(device), kind="image/png")
            except PolicyError as error:
                return self.json({"error": str(error)}, 400)
            except ValueError:
                return self.json({"error": "截图参数错误"}, 400)
        if path == "/live":
            if not csrf:
                return self.json({"error": "登录已过期"}, 401)
            counts, errors = self.s.connection_status()
            pending_count = sum(1 for r in self.s.store.grants() if r["state"] == "pending")
            return self.json({"connections": counts, "errors": list(errors), "enabled": self.s.store.settings()["enabled"],
                              "devices": self.s.device_status(), "pending": pending_count})
        if path == "/audit":
            if not csrf:
                return self.login_form(status=401)
            logs = "".join(
                f'<li><time>{e(when(r["at"]))}</time><strong>{e(AUDIT.get(r["event"],r["event"]))}</strong>'
                f'<span>{e(r["subject"])}</span></li>' for r in self.s.store.audit()
            ) or '<li class="empty">暂无记录。</li>'
            return self.send(page("操作记录", '<section class="paper"><header class="section-head">'
                                  '<h1>操作记录</h1><a href="/">返回主页</a></header>'
                                  f'<ul class="audit">{logs}</ul></section>', admin=True))
        if path in ("/", "/login"):
            return self.dashboard(csrf) if csrf else self.login_form()
        return self.fail(404, "页面不存在")

    def read_form(self):
        if self.headers.get("Origin", "") != self.origin or not self.private_host_ok():
            raise PolicyError("请求的来源和控制台地址不符")
        if self.headers.get("Transfer-Encoding") or self.headers.get_content_type() != "application/x-www-form-urlencoded":
            raise PolicyError("仅接受同源表单")
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if not 0 < n <= 24000:
                raise ValueError()
            parsed = parse_qs(self.rfile.read(n).decode(), keep_blank_values=True, max_num_fields=12)
            if any(len(v) != 1 for v in parsed.values()):
                raise ValueError()
            return {k: v[0] for k, v in parsed.items()}
        except (UnicodeDecodeError, ValueError, OSError):
            raise PolicyError("表单格式有误或过大") from None

    def do_POST(self):
        path = self.path.partition("?")[0]
        args = {}
        try:
            args = self.read_form()
            if path == "/login":
                control = args.get("next") == "control" and self.control_available()
                device = self.control_target(args.get("device", "")) if control else ""
                if not self.rate("login", 8, 180):
                    return self.login_form("登录尝试过多，稍后再试", 429, control=control, control_device=device)
                token = self.s.login(args.get("password", ""), private=self.server.private)
                if not token:
                    return self.login_form("管理员口令不匹配", 401, control=control, control_device=device)
                return self.send("", HTTPStatus.SEE_OTHER, hdr={"Location": self.control_url(device) if control else "/",
                                                                "Set-Cookie": self.cookie(token)})
            if path == "/join":
                if not self.rate("join", 12, 120):
                    return self.fail(429, "申请过于频繁")
                if not args.get("invite") and not self.sessions.allow("public-join", 48, 60):
                    return self.fail(429, "申请队列繁忙，请稍后再试")
                receipt = self.s.apply(args, self.source())
                return self.receipt_form(receipt)
            if path == "/receipt":
                if not self.rate("receipt", 60, 60):
                    return self.fail(429, "查询过于频繁")
                return self.receipt_form(args.get("receipt", ""))
            if path == "/device/probe":
                csrf = self.sessions.get(self.session())
                if not csrf or not secrets.compare_digest(csrf.encode(), args.get("csrf", "").encode()):
                    return self.json({"error": "会话失效或来源不符"}, 403)
                if not self.rate("manual-device-probe", 24, 60):
                    return self.json({"error": "检测过于频繁，请稍后再试"}, 429)
                info = self.s.refresh_device_status(args.get("device", ""))
                return self.json({"device": info})
            if path in ("/control/video/lease", "/control/camera/lease", "/control/mic/lease"):
                if not self.control_available():
                    return self.json({"error": "当前入口未启用手机控制"}, 404)
                session = self.session()
                csrf = self.sessions.get(session)
                if not csrf or not secrets.compare_digest(csrf.encode(), args.get("csrf", "").encode()):
                    return self.json({"error": "会话失效或来源不符"}, 403)
                view = args.get("view", "")
                action = args.get("operation", "")
                if action not in ("renew", "stop") or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", view):
                    return self.json({"error": "实时媒体参数错误"}, 400)
                lease_fn = {
                    "/control/video/lease": self.s.control.video_lease_action,
                    "/control/camera/lease": self.s.control.camera_lease_action,
                    "/control/mic/lease": self.s.control.mic_lease_action,
                }[path]
                active = lease_fn(args.get("device", ""), session, view, stop=action == "stop")
                return self.json({"ok": active}, 200 if active or action == "stop" else 409)
            if path == "/control/input":
                if not self.control_available():
                    return self.json({"error": "当前入口未启用手机控制"}, 404)
                csrf = self.sessions.get(self.session())
                if not csrf or not secrets.compare_digest(csrf.encode(), args.get("csrf", "").encode()):
                    return self.json({"error": "会话失效或来源不符"}, 403)
                op = args.get("operation")
                live_touch = op in {"live-tap", "live-swipe"}
                if not self.rate("live-touch" if live_touch else "phone-input", 300 if live_touch else 60, 60):
                    return self.json({"error": "操作过于频繁，请稍后再试"}, 429)
                device = self.control_device(args.get("device"))
                if op in {"live-tap", "live-swipe", "clipboard-read", "clipboard-write"}:
                    try:
                        return self.json(self.s.control.video_input(device, self.session(), args.get("view", ""), op, args))
                    except LiveControlClosed as error:
                        return self.json({"error": str(error)}, 409)
                if op == "request-authorization":
                    if not self.rate("phone-approval", 6, 60):
                        return self.json({"error": "授权请求过于频繁，请先检查手机屏幕"}, 429)
                    authorized = self.s.control.request_authorization(device)
                    self.s.store.event("phone_input", f"{device.id}:request-authorization")
                    return self.json({"ok": True, "authorized": authorized})
                if args.get("operation") == "pair-adb":
                    if not self.pairing_available():
                        return self.json({"error": "当前管理入口未开放无线调试配对"}, 403)
                    if not self.rate("phone-pair", 4, 60):
                        return self.json({"error": "配对尝试过多，请稍后重试"}, 429)
                    self.s.control.pair(device, args.get("pairing_code", ""))
                    self.s.store.event("phone_input", f"{device.id}:pair-adb")
                    return self.json({"ok": True, "paired": True})
                self.s.control.input(device, args)
                self.s.store.event("phone_input", f"{device.id}:{args['operation']}")
                return self.json({"ok": True})
            if path != "/action":
                return self.fail(404, "页面不存在")
            token = self.session()
            csrf = self.sessions.get(token)
            if not csrf or not secrets.compare_digest(csrf.encode(), args.get("csrf", "").encode()):
                return self.fail(403, "会话失效或表单已过期，请重新登录")
            action = args.get("action")
            if action == "device-public-adb" and not self.public_adb_settings_available():
                return self.fail(403, "公网 ADB 设置只允许从 HTTPS 或私有管理入口更改")
            if action == "device-profile":
                if not self.public_adb_settings_available():
                    return self.fail(403, "当前管理入口未开放取回 APK 票据")
                if not self.rate("device-profile", 6, 60):
                    return self.fail(429, "取回操作过于频繁，请稍后再试")
            if action == "logout":
                self.sessions.close(token)
                return self.send("", 303, hdr={"Location": "/", "Set-Cookie": self.cookie("", age=0)})
            if (self.s.c.public_adb and self.s.c.allow_insecure_public_http and not self.server.private
                    and os.environ.get("DROIDLATCH_DEV_HTTP_ADMIN") != "1"):
                return self.fail(403, "公网 HTTP 控制台仅供查看，请到私有管理入口审批或变更设置")
            result = self.s.mutate(action, args)
            if isinstance(result, dict):
                if "link" in result:
                    url = self.s.c.origin + "/join?scope=" + result["link"]
                    prompt = (ai_prompts.certificate_for(url, public_http=self.s.c.allow_insecure_public_http,
                                                      bundle=self.server.cli_bundle)
                              if result.get("ai_certificate") else None)
                    return self.dashboard(csrf, fixed_link=(result["label"], url), cert_prompt=prompt)
                return self.dashboard(csrf, profile=result)
            if result:
                return self.dashboard(csrf, invite=self.s.c.origin + "/join#" + result)
            if action and action.startswith("device-"):
                return self.send("", 303, hdr={"Location": "/#managed-devices"})
            section = "/#grants" if action == "grant-alias" else "/#requests" if action in ("approved", "rejected") else "/"
            return self.send("", 303, hdr={"Location": section})
        except PolicyError as ex:
            # POST validation errors are safe to show; no user content is interpolated unescaped.
            if path == "/join":
                return self.join_form(str(ex), 400, scope=args.get("scope", ""))
            if path in ("/control/input", "/device/probe"):
                return self.json({"error": str(ex)}, 400)
            return self.fail(400, str(ex))
        except (OSError, RuntimeError):
            logging.error("Request failed while applying local state")
            return self.fail(503, "服务暂时不可用，请联系管理员")

    def login_form(self, message="", status=200, *, control=False, control_device=""):
        transport = notices("当前是公网 HTTP，口令和会话在传输时未加密。", True) if self.s.c.allow_insecure_public_http and not self.server.private else ""
        title = "登录手机控制" if control else "访问控制台"
        next_field = hidden("next", "control") + hidden("device", control_device) if control else ""
        self.send(page("控制台登录", f"""<section class="paper narrow">
        <p class="kicker">管理控制台</p><h1>{title}</h1><p>请使用管理员口令登录。</p>
        {transport}{notices(message, True)}<form method="post" action="/login">
        {next_field}
        <label>管理员口令<input type="password" name="password" autocomplete="current-password" required maxlength="256"></label>
        <button>登录</button></form></section>"""), status)

    def join_form(self, message="", status=200, *, scope=""):
        settings = self.s.store.settings()
        if not settings["intake"]:
            return self.send(page("请求访问", f'<section class="paper narrow"><h1>暂不接受新申请</h1>'
                                  f'{notices(message, True)}<p>请联系管理员开启申请。已提交的申请仍可查询。</p>'
                                  '<a href="/receipt">查询申请状态</a></section>'), status)
        target = None
        if scope:
            target = self.s.store.linked_device(scope)
            if target not in self.s.available_devices():
                return self.fail(400, "设备申请链接已作废或目标手机已暂停")
            target_control = f'<p class="notice">只申请：{e(self.s.devices[target].label)}</p>{hidden("scope", scope)}'
            native = target in self.s.public_ports()
        else:
            options = "".join(f'<option value="{e(d.id)}">{e(d.label)}</option>'
                              for d in self.s.devices.values() if d.id in self.s.available_devices())
            target_control = ('<label>目标手机<select name="device"><option value="">请选择手机（用邀请码可留空）</option>'
                              + options + '</select></label>'
                              '<label>邀请代码（可选）<input name="invite" data-fragment maxlength="60" autocomplete="off"></label>')
            native = bool(self.s.public_ports())
        tls_name = "证书中继" if self.s.relay else "SSH 中继"
        method_control = (f'<label>接入方式<select name="method"><option value="relay">{tls_name}</option>'
                          '<option value="native">原生 ADB（手动登记公钥）</option></select></label>' if native else
                          hidden("method", "relay"))
        relay_key = "客户端公开证书（PEM）" if self.s.relay else "OpenSSH 公钥"
        detail = (f'原生 ADB 请粘贴官方客户端的 <code>adbkey.pub</code>；{tls_name}请粘贴{relay_key}。' if native
                  else f'请粘贴{relay_key}。')
        credential = ('<label>公开凭据<textarea name="key" required maxlength="10000" rows="5" autocomplete="off"></textarea></label>'
                      f'<p class="hint">{detail}不要提交私钥或密码。</p>')
        direct = ""
        if native:
            ports = self.s.public_ports()
            rows = []
            if settings["enabled"]:
                for ident, port in ports.items():
                    if target and ident != target:
                        continue
                    command = f"adb connect {self.s.c.public_adb.host}:{port}"
                    rows.append(f'<label>{e(self.s.devices[ident].label)}<input readonly value="{e(command)}" '
                                'data-copy data-copy-label="复制 ADB 命令"></label>')
            if rows:
                direct = ('<section class="controls"><h2>原生 ADB · 连接即申请</h2>'
                          '<p>首次运行对应命令会发出申请，此时不会接通手机。管理员同意后，再运行同一条命令。</p>'
                          + "".join(rows) + '</section><h2>其他接入方式</h2>')
            else:
                direct = notices("原生 ADB 当前未开启远程入口。")
        self.send(page("请求访问", f"""<section class="paper narrow">
        <p class="kicker">DroidLatch</p><h1>请求远程访问</h1><p>管理员批准前不会放行。</p>
        {notices(message, True)}{direct}<form method="post" action="/join">
        {target_control}{method_control}
        <label>显示名称<input name="name" maxlength="48" autocomplete="nickname" required></label>
        {credential}
        <button>提交申请</button></form></section>"""), status)

    def control_media_presence(self, kind="video"):
        # EventSource stays connected even when a background tab throttles JS timers.
        if self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
            return self.json({"error": "实时连接只允许来自控制台"}, 403)
        if not self.rate(f"{kind}-presence", 30, 60):
            return self.json({"error": "实时保活请求过于频繁"}, 429)
        session = self.session()
        try:
            query = parse_qs(self.path.partition("?")[2], max_num_fields=2)
            device = self.control_device(query.get("device", [""])[0])
            view = query.get("view", [""])[0]
            if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", view):
                raise PolicyError("实时媒体参数错误")
        except (PolicyError, ValueError) as error:
            return self.json({"error": str(error)}, 400)

        lease_fn = {
            "video": self.s.control.video_lease_action,
            "camera": self.s.control.camera_lease_action,
            "mic": self.s.control.mic_lease_action,
        }[kind]

        def renew():
            return (self.sessions.get(session) and device.id in self.s.devices
                    and device.id not in self.s.paused_devices and not self.s.fault
                    and self.s.control.enabled
                    and lease_fn(device.id, session, view))

        if not renew():
            return self.json({"error": "实时会话已关闭"}, 409)
        self.send_response(200)
        for key, value in {
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-store",
            "Connection": "close",
            "X-Accel-Buffering": "no",
            "X-Content-Type-Options": "nosniff",
        }.items():
            self.send_header(key, value)
        self.close_connection = True
        try:
            self.end_headers()
            while True:
                self.wfile.write(b": connected\n\n")
                self.wfile.flush()
                time.sleep(7)
                if not renew():
                    break
        except OSError:
            pass

    def _stream_media_response(self, content_type, stream, permitted, empty_error):
        first = next(stream, None)
        if first is None or not permitted():
            return self.json({"error": empty_error}, 502)
        self.send_response(200)
        for k, v in {
            "Content-Type": content_type,
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Cross-Origin-Resource-Policy": "same-origin",
            "X-Accel-Buffering": "no",
            "Connection": "close",
        }.items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(first)
            self.wfile.flush()
            for block in stream:
                self.wfile.write(block)
                self.wfile.flush()
        except OSError:
            pass
        finally:
            self.close_connection = True

    def control_video(self):
        if self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
            return self.json({"error": "实时画面只允许从本控制台打开"}, 403)
        session = self.session()
        if not self.rate("video", 20, 60):
            return self.json({"error": "实时画面请求过于频繁"}, 429)
        try:
            query = parse_qs(self.path.partition("?")[2], max_num_fields=4)
            device = self.control_device(query.get("device", [""])[0])
            view = query.get("view", [""])[0]
            profile = query.get("profile", ["balanced"])[0]
            kbps = query.get("kbps", [""])[0]
            select_video_profile(profile, kbps)
            if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", view):
                raise PolicyError("实时画面参数错误")
        except (PolicyError, ValueError) as error:
            return self.json({"error": str(error)}, 400)

        def permitted():
            return (self.sessions.get(session) and self.control_available() and
                    self.s.control.enabled and device.id in self.s.devices and
                    device.id not in self.s.paused_devices and not self.s.fault)

        try:
            with self.s.control.video(device, permitted, owner=session, view=view, profile=profile, kbps=kbps) as stream:
                self._stream_media_response("video/mp4", stream, permitted, "手机没有返回实时画面，请使用截图模式")
        except PolicyError as error:
            return self.json({"error": str(error)}, 400)

    def control_camera(self):
        if self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
            return self.json({"error": "摄像头预览只允许从本控制台打开"}, 403)
        session = self.session()
        if not self.rate("camera", 20, 60):
            return self.json({"error": "摄像头请求过于频繁"}, 429)
        try:
            query = parse_qs(self.path.partition("?")[2], max_num_fields=5)
            device = self.control_device(query.get("device", [""])[0])
            view = query.get("view", [""])[0]
            facing = select_camera_facing(query.get("facing", ["back"])[0])
            profile = query.get("profile", ["balanced"])[0]
            kbps = query.get("kbps", [""])[0]
            select_video_profile(profile, kbps)
            if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", view):
                raise PolicyError("摄像头参数错误")
        except (PolicyError, ValueError) as error:
            return self.json({"error": str(error)}, 400)

        def permitted():
            return (self.sessions.get(session) and self.control_available() and
                    self.s.control.enabled and device.id in self.s.devices and
                    device.id not in self.s.paused_devices and not self.s.fault)

        try:
            with self.s.control.camera(
                device, permitted, owner=session, view=view, facing=facing, profile=profile, kbps=kbps,
            ) as stream:
                self._stream_media_response("video/mp4", stream, permitted, "手机没有返回摄像头画面")
        except PolicyError as error:
            return self.json({"error": str(error)}, 400)

    def control_mic(self):
        if self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
            return self.json({"error": "麦克风收音只允许从本控制台打开"}, 403)
        session = self.session()
        if not self.rate("mic", 20, 60):
            return self.json({"error": "麦克风请求过于频繁"}, 429)
        try:
            query = parse_qs(self.path.partition("?")[2], max_num_fields=2)
            device = self.control_device(query.get("device", [""])[0])
            view = query.get("view", [""])[0]
            if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", view):
                raise PolicyError("麦克风参数错误")
        except (PolicyError, ValueError) as error:
            return self.json({"error": str(error)}, 400)

        def permitted():
            return (self.sessions.get(session) and self.control_available() and
                    self.s.control.enabled and device.id in self.s.devices and
                    device.id not in self.s.paused_devices and not self.s.fault)

        try:
            with self.s.control.mic(device, permitted, owner=session, view=view) as stream:
                self._stream_media_response("audio/mp4", stream, permitted, "手机没有返回麦克风音频")
        except PolicyError as error:
            return self.json({"error": str(error)}, 400)

    def control_page(self, csrf, selected=""):
        available = [d for d in self.s.devices.values() if d.id not in self.s.paused_devices]
        options = ('<option value="">请选择手机</option>' if len(available) != 1 else "")
        options += "".join(f'<option value="{e(d.id)}"{" selected" if d.id == selected else ""}'
                           f' data-legacy="{int(d.transport == "legacy")}"'
                           f' data-pair="{int(bool(d.transport == "native-tls" and d.bridge and d.bridge.pair_port and self.pairing_available()))}">'
                           f'{e(d.label)}</option>' for d in available)
        pair_warning = ('<p class="notice danger">当前是公网 HTTP，配对码会明文传输。'
                        '请只在你信任的网络使用，不要分享配对码。</p>'
                        if self.public_http_pairing() and self.pairing_available() else "")
        live = bool(getattr(getattr(self.s, "control", None), "video_available", False))
        cam_live = bool(getattr(getattr(self.s, "control", None), "camera_available", live))
        mic_live = bool(getattr(getattr(self.s, "control", None), "mic_available", live))
        self.send(page("手机控制", f"""<section class="paper phone-panel" data-phone-control
         data-csrf="{e(csrf)}" data-video-enabled="{int(live)}"
         data-camera-enabled="{int(cam_live)}" data-mic-enabled="{int(mic_live)}">
        <header class="phone-header">
          <div class="phone-title-group"><a class="phone-return" href="/">‹ 返回控制台</a><h1>手机控制</h1></div>
          <label class="phone-device-picker">当前手机<select data-phone-device>{options}</select></label>
        </header>
        <p class="device-alert" data-device-alert role="alert" hidden>请先在上方「当前手机」下拉框选择一台手机，再进行实时控制、摄像头或麦克风操作。</p>
        <div class="control-tabs" role="tablist" aria-label="控制功能切换">
          <button type="button" class="control-tab is-active" role="tab" aria-selected="true" data-control-tab="screen">
            <span class="tab-dot" data-tab-dot="screen"></span>实时控制
          </button>
          <button type="button" class="control-tab" role="tab" aria-selected="false" data-control-tab="media">
            <span class="tab-dot" data-tab-dot="media"></span>摄像头与麦克风
          </button>
        </div>
        <div class="tab-panel tab-panel-screen" data-tab-panel="screen" role="tabpanel">
          <section class="phone-view" aria-label="手机画面">
            <div class="phone-view-bar">
              <div class="bar-left"><strong>手机画面</strong><span class="status-pill" data-phone-mode>按需截图</span></div>
              <div class="bar-right">
                <button type="button" class="bar-btn" data-device-status>手机状态</button>
                <button type="button" class="bar-btn" data-fullscreen-screen aria-pressed="false">全屏</button>
              </div>
            </div>
            <div class="phone-view-actions">
              <button type="button" class="toggle-switch" role="switch" aria-pressed="false" data-toggle-video>开启实时画面</button>
              <button type="button" class="phone-primary" data-refresh-screen>刷新截图</button>
            </div>
            <div class="phone-top-keys" aria-label="快捷按键">
              <button type="button" class="dark-key" data-phone-key="wake">唤醒</button>
              <button type="button" class="dark-key" data-phone-key="sleep">息屏</button>
              <button type="button" class="dark-key" data-phone-key="back">返回</button>
              <button type="button" class="dark-key" data-phone-key="home">主页</button>
            </div>
            <label class="phone-quality">实时码率
              <select data-video-quality>
                <option value="low">流畅 · 0.6 Mbps</option>
                <option value="balanced" selected>均衡 · 1.2 Mbps</option>
                <option value="high">清晰 · 2.4 Mbps</option>
                <option value="custom">自定义 · 0.01–0.60 Mbps</option>
              </select>
            </label>
            <div class="phone-custom-quality" data-custom-quality hidden>
              <label>自定义码率（Mbps）
                <input type="number" min="0.01" max="0.60" step="0.01" value="0.30" inputmode="decimal" data-video-bitrate>
              </label>
              <button type="button" class="ghost" data-apply-bitrate>应用码率</button>
            </div>
            <button type="button" class="phone-resume" data-resume-video hidden>播放实时画面</button>
            <div class="phone-screen-wrap" data-screen-wrap>
              <div class="fullscreen-bar" data-fullscreen-bar>
                <button type="button" class="dark-key" data-phone-key="wake">唤醒</button>
                <button type="button" class="dark-key" data-phone-key="sleep">息屏</button>
                <button type="button" class="dark-key" data-phone-key="back">返回</button>
                <button type="button" class="dark-key" data-phone-key="home">主页</button>
                <button type="button" class="bar-btn" data-exit-fullscreen>退出全屏</button>
              </div>
              <div class="phone-screen">
                <video data-live-video muted playsinline aria-label="实时手机画面" hidden></video>
                <img data-phone-image alt="当前手机截图" hidden>
                <div class="phone-empty"><span aria-hidden="true"></span><strong data-screen-title>尚未显示手机画面</strong><p data-screen-caption>点上方开关开启实时画面，或点「刷新截图」。</p></div>
              </div>
            </div>
            <p class="phone-input-feedback" data-phone-input role="status" hidden></p>
          </section>
          <aside class="phone-tools" aria-label="控制工具">
            <h2>状态与工具</h2>
            <p class="phone-feedback" role="status" data-phone-status>打开实时画面或刷新截图即可操作手机。</p>
            <p class="phone-help">在画面上直接点按或滑动（支持边缘滑出不断触）。实时画面默认静音，切到「摄像头与麦克风」标签不中断投屏。</p>
            <details class="pair-panel" data-live-clipboard hidden>
              <summary>文字剪贴板</summary>
              <label>文字<textarea data-clipboard-text rows="3" maxlength="2048" autocomplete="off"></textarea></label>
              <div class="row-actions">
                <button class="ghost" type="button" data-clipboard-read>读取手机剪贴板</button>
                <button class="ghost" type="button" data-clipboard-write>粘贴到手机</button>
              </div>
            </details>
            <button type="button" class="ghost" data-request-authorization hidden>重新请求手机授权</button>
            <details class="pair-panel" data-native-pair hidden><summary>无线调试配对</summary>
              {pair_warning}
              <ol>
                <li>在手机 Bridge 点「准备网页配对并打开开发者选项」。</li>
                <li>打开「无线调试 → 使用配对码配对」，让手机停在弹窗。</li>
                <li>在此输入 6 位配对码，再点「配对并刷新」。</li>
              </ol>
              <label>手机配对码<input type="password" inputmode="numeric" maxlength="6" autocomplete="off"
                pattern="[0-9]{{6}}" data-pairing-code></label>
              <button type="button" class="ghost" data-pair-adb>配对并刷新</button>
              <p class="hint">找不到配对端口时，可用 Bridge 手动指定。配对码不写入日志。</p>
            </details>
          </aside>
        </div>
        <div class="tab-panel tab-panel-media" data-tab-panel="media" role="tabpanel" hidden>
          <div class="media-grid">
          <section class="media-card" aria-label="独立摄像头预览">
            <div class="phone-view-bar"><strong>摄像头预览</strong><span class="status-pill" data-camera-mode>已关闭</span></div>
            <div class="phone-view-actions">
              <button type="button" class="toggle-switch" role="switch" aria-pressed="false" data-toggle-camera>开启摄像头预览</button>
              <select data-camera-facing aria-label="摄像头镜头">
                <option value="back" selected>后置镜头</option>
                <option value="front">前置镜头</option>
              </select>
              <button type="button" class="ghost" data-flip-camera>前后翻转</button>
              <button type="button" class="ghost" data-camera-rotate>旋转 90°</button>
              <button type="button" class="ghost" data-camera-mirror aria-pressed="false">水平镜像</button>
            </div>
            <label class="phone-quality">摄像头码率
              <select data-camera-quality>
                <option value="preset:150">极省流量 · 0.15 Mbps</option>
                <option value="preset:300" selected>省流 · 0.30 Mbps</option>
                <option value="low">流畅 · 0.60 Mbps</option>
                <option value="balanced">均衡 · 1.20 Mbps</option>
                <option value="high">清晰 · 2.40 Mbps</option>
                <option value="custom">自定义 · 0.01–0.60 Mbps</option>
              </select>
            </label>
            <div class="phone-custom-quality" data-camera-custom-quality hidden>
              <label>摄像头自定义码率（Mbps）
                <input type="number" min="0.01" max="0.60" step="0.01" value="0.20" inputmode="decimal" data-camera-bitrate>
              </label>
              <button type="button" class="ghost" data-apply-camera-bitrate>应用码率</button>
            </div>
            <button type="button" class="phone-resume" data-resume-camera hidden>播放摄像头画面</button>
            <div class="camera-stage" data-camera-stage hidden>
              <video data-camera-video muted playsinline aria-label="手机摄像头实时画面" hidden></video>
            </div>
            <p class="phone-feedback" role="status" data-camera-status>默认关闭；仅查看摄像头画面，不收音，切镜头或切标签不影响投屏或麦克风。</p>
          </section>
          <section class="media-card" aria-label="独立麦克风收音">
            <div class="phone-view-bar"><strong>麦克风收音</strong><span class="status-pill" data-mic-mode>已关闭</span></div>
            <div class="phone-view-actions">
              <button type="button" class="toggle-switch" role="switch" aria-pressed="false" data-toggle-mic>开启麦克风收音</button>
              <button type="button" class="phone-resume" data-resume-mic hidden>点击播放音频</button>
            </div>
            <audio data-mic-audio playsinline aria-label="手机麦克风实时音频" hidden></audio>
            <p class="phone-feedback" role="status" data-mic-status>默认关闭；仅收听手机现场麦克风，不混入系统媒体音频，不启动摄像头。</p>
          </section>
          </div>
        </div>
        <dialog class="status-dialog" data-status-dialog aria-label="手机当前状态">
          <div class="dialog-head">
            <h2 data-status-title>手机当前状态</h2>
            <button type="button" class="ghost dialog-close" data-close-status>关闭</button>
          </div>
          <div class="dialog-body" data-status-body>
            <p class="hint">正在获取手机状态…</p>
          </div>
          <div class="dialog-foot">
            <button type="button" class="ghost" data-refresh-status>重新获取</button>
            <button type="button" data-close-status>知道了</button>
          </div>
        </dialog>
        </section><script src="/assets/control.js?v=scrcpy-16" defer></script>""", admin=True), blob_media=True)

    def receipt_form(self, token=""):
        row = self.s.store.receipt(token) if token else None
        devices = self.s.devices
        label = devices[row["device"]].label if row and row["device"] in devices else ""
        msg = notices("未找到这笔申请。请使用提交后显示的查询链接。", True) if token and not row else ""
        if row:
            url = self.s.c.origin + "/receipt#" + token
            msg = f'<h2>{e(STATUSES.get(row["state"], row["state"]))}</h2><p>{e(label)} · {e(row["name"])}</p>'
            msg += f'<label>保存查询链接<input value="{e(url)}" readonly data-copy></label>'
            if row["state"] == "approved":
                enabled = self.s.store.settings()["enabled"]
                counts, errors = self.s.connection_status()
                port = row["port"]
                native = row["fingerprint"].startswith("ADB-SHA256:")
                if enabled and native and str(row["id"]) in counts and (fixed_port := self.s.public_ports().get(row["device"])):
                    msg += f'<p>使用提交公钥的那台电脑，直接运行：</p><pre>{e(f"adb connect {self.s.c.public_adb.host}:{fixed_port}")}</pre>'
                elif enabled and port and str(row["id"]) in counts:
                    c = self.s.c
                    if c.relay:
                        command = (f"python -m droidlatch relay-client --host {c.relay.host} --port {c.relay.port} "
                                   f"--grant {row['id']} --ca server-ca.crt --cert client.crt --key client.key")
                        msg += f'<p>在终端启动加密连接，并保持它运行：</p><pre>{e(command)}</pre>'
                    else:
                        command = (f"ssh -NT -o ExitOnForwardFailure=yes -p {c.ssh_port} "
                                   f"-L 127.0.0.1:15555:127.0.0.1:{port} {c.ssh_user}@{c.ssh_host}")
                        msg += f'<p>在终端打开 SSH 转发，并保持它运行：</p><pre>{e(command)}</pre>'
                    msg += '<p>然后在另一个终端运行：</p><pre>adb connect 127.0.0.1:15555</pre>'
                    msg += '<p class="hint">首次 ADB 接入时，由手机端确认设备的调试授权。</p>'
                elif row["device"] in self.s.paused_devices:
                    msg += notices("授权已保留，这台手机已暂停远程访问。")
                elif enabled and row["id"] in errors:
                    msg += notices("连接通道启动失败，请联系管理员。", True)
                else:
                    msg += notices("授权已保留，当前远程入口关闭。")
            elif row["state"] == "pending":
                msg += '<p class="hint">不必重复提交。管理员处理后，回到这个页面查询结果。</p>'
        body = f"""<section class="paper narrow"><h1>查看申请</h1>{msg}
        <form method="post" action="/receipt">
        <label>查询代码<input value="{e(token)}" name="receipt" data-fragment maxlength="56" autocomplete="off" required></label>
        <button>查询状态</button></form></section>"""
        self.send(page("查看申请", body))

    def device_adb_commands(self, device, public_port, active):
        def copy_command(label, command):
            return (f'<label>{e(label)}<input readonly spellcheck="false" value="{e(command)}" '
                    'data-copy data-copy-label="复制命令"></label>')

        if not active:
            public = '<p class="hint">远程访问已关闭或此设备已暂停。</p>'
        elif public_port is None:
            public = '<p class="hint">未配置这台手机的公网原生 ADB 入口。</p>'
        else:
            public = copy_command("公网直连 · 在你的电脑运行",
                                  f"adb connect {self.s.c.public_adb.host}:{public_port}")
            public += '<p class="hint">首次连接提交申请，管理员批准后在同一台电脑重试。</p>'

        server = ""
        if active and (control := self.s.c.control):
            adb = f"adb -H 127.0.0.1 -P {control.adb_port}"
            server = copy_command("连接设备 · 仅在服务器终端运行", f"{adb} connect 127.0.0.1:{device.port}")
            if device.transport == "native-tls" and device.bridge and device.bridge.pair_port:
                server += copy_command("首次授权 · 仅在服务器终端运行",
                                       f"{adb} pair 127.0.0.1:{device.bridge.pair_port}")
                server += '<p class="hint">先在手机 APK 启动临时配对桥；六位码等终端提示后再输入。</p>'
            elif device.transport == "legacy":
                server += '<p class="hint">首次连接请在手机上确认「允许 USB 调试」。</p>'
        return '<details><summary>ADB 连接命令</summary>' + public + server + '</details>'

    def device_section(self, csrf, profile, health, devices, enabled):
        rows = []
        public_ports = self.s.public_ports() if enabled else {}
        switches = self.s.public_adb_switches() if self.public_adb_settings_available() else {}
        for device in devices.values():
            ident = device.id
            state = health.get(ident, {"state": "unknown", "last_seen": None, "checked_at": None})
            paused = state["state"] == "paused"
            toggle = button("device-resume" if paused else "device-pause", csrf,
                            "恢复远程访问" if paused else "暂停远程访问", ident=ident)
            transport = "Android 无线调试 TLS" if device.transport == "native-tls" else "传统 ADB"
            connection, actions = "<p class=\"hint\">连接由部署配置维护。</p>", ""
            if device.bridge:
                connection = f'<p>桥接服务：<code>{e(device.bridge.host)}:{device.bridge.port}</code></p>'
                actions = ""
                if self.public_adb_settings_available():
                    actions = (f'<form method="post" action="/action#apk-profile">'
                               f'{hidden("csrf",csrf)}{hidden("action","device-profile")}{hidden("id",ident)}'
                               '<button class="ghost" type="submit">取回 APK 票据</button></form>')
                actions += button("device-rotate", csrf, "更换连接凭据", ident=ident)
            if paused:
                actions += button("device-remove", csrf, "删除设备", ident=ident, danger=True)
            elif state["state"] in {"unknown", "offline"}:
                connection += '<p class="hint">如需清理无效设备，先暂停，再点「删除设备」。</p>'
            cert_launcher = ""
            if not paused and self.s.relay and self.s.store.settings()["intake"]:
                cert_launcher = (f'<form method="post" action="/action#ai-prompts">'
                                 f'{hidden("csrf",csrf)}{hidden("action","device-ai-certificate")}{hidden("id",ident)}'
                                 '<button class="ghost" type="submit">生成证书 AI 提示词</button></form>')
            native_prompt = ""
            if not paused and (ai_port := public_ports.get(ident)):
                prompt = ai_prompts.native_for(self.s.c.public_adb.host, ai_port)
                native_prompt = (f'<button type="button" class="ghost" data-copy-text="{e(prompt)}">'
                                 '复制原生 ADB 提示词</button>')
            links = button("device-link", csrf, "复制固定申请链接", ident=ident)
            links += button("device-link-renew", csrf, "作废并重发链接", ident=ident)
            form = (f'<form method="post" action="/action">{hidden("csrf", csrf)}{hidden("action", "device-rename")}'
                    f'{hidden("id", ident)}<label>显示名称<input name="label" value="{e(device.label)}" '
                    'maxlength="64" required></label><button class="ghost">保存名称</button></form>')
            last_seen = state["last_seen"]
            checked = state.get("checked_at") or 0
            refresh = (f'<button type="button" class="ghost" data-refresh-device data-csrf="{e(csrf)}"'
                       f' {"disabled" if paused else ""}>刷新状态</button>')
            open_control = ""
            if self.control_available() and not paused:
                open_control = f'<a class="control-link compact" href="{e(self.control_url(ident))}">控制手机</a>'
            public_toggle = ""
            if ident in switches and (not paused or switches[ident]):
                on = switches[ident]
                values = hidden("action", "device-public-adb") + hidden("csrf", csrf) + hidden("id", ident) + hidden("value", 0 if on else 1)
                public_toggle = (
                    f'<form class="inline" method="post" action="/action">{values}'
                    f'<button class="toggle-switch light-switch compact-switch" role="switch" '
                    f'aria-pressed="{"true" if on else "false"}">公网 ADB</button></form>'
                )
            copy_adb = ""
            if (port := public_ports.get(ident)) and not paused:
                command = f"adb connect {self.s.c.public_adb.host}:{port}"
                copy_adb = (f'<button type="button" class="ghost" data-copy-text="{e(command)}" '
                            'data-copy-adb>复制直连 ADB</button>')
            pair_link = ""
            if not paused and self.pairing_available() and device.transport == "native-tls" and device.bridge and device.bridge.pair_port:
                pair_link = f'<a class="control-link compact" href="{e(self.control_url(ident))}#pair">无线配对</a>'
            secondary = native_prompt + cert_launcher + toggle + actions
            more_menu = (f'<details class="more-actions"><summary>更多操作</summary>'
                         f'<div class="more-actions-body">{secondary}</div></details>') if secondary else ""
            rows.append(
                f'<li data-device="{e(ident)}"><div><strong>{e(device.label)}</strong>'
                f'<p>最近连通：<time data-seen data-epoch="{last_seen or 0}">'
                f'{e(when(last_seen)) if last_seen else "无记录"}</time></p>'
                f'<p>检测时间：<time data-checked-time data-epoch="{checked / 1000}">'
                f'{e(when(checked / 1000)) if checked else "无记录"}</time> <span data-probe-message role="status"></span></p>'
                f'<details><summary>查看配置</summary><p>设备 ID：<code>{e(ident)}</code><br>'
                f'ADB 类型：{e(transport)}<br>服务器本地转发：<code>127.0.0.1:{device.port}</code></p>'
                + connection + form + '<div class="row-actions">' + links + '</div></details>'
                + self.device_adb_commands(device, public_ports.get(ident), enabled and not paused) + '</div>'
                f'<div class="row-actions"><span class="badge {"on" if state["state"] == "online" else ""}" data-device-state>'
                f'{DEVICE_STATES[state["state"]]}</span>{open_control}{public_toggle}{copy_adb}{pair_link}{refresh}{more_menu}</div></li>')
        data = ""
        profiled = devices.get(profile["device"]) if profile else None
        if profiled and profiled.bridge:
            warning = '当前是公网 HTTP，票据会明文传输。' if self.s.c.allow_insecure_public_http and not self.server.private else ""
            data = (f'<div class="controls" id="apk-profile"><p class="notice">配置只在这次操作显示。{warning}请勿转发票据。</p>'
                    f'<label>APK 服务器地址<input value="{e(profiled.bridge.host)}" readonly data-copy data-copy-label="复制服务器"></label>'
                    f'<label>设备配置 JSON<input value="{e(profile["profile"])}" readonly data-copy data-copy-label="复制 APK 票据"></label>'
                    '<p>粘贴到现有 APK，开启 Android 无线调试，本机连接端口留空自动发现。</p></div>')
        add = ""
        if self.s.managed:
            warning = ('<p class="hint">当前网页使用公网 HTTP，专用配置在传输时未加密。请只在可信网络获取。</p>'
                       if self.s.c.allow_insecure_public_http else "")
            add = (f'<div class="controls">{warning}'
                   f'<form method="post" action="/action">{hidden("csrf",csrf)}{hidden("action","device-add")}'
                   '<label>新手机名称<input name="label" maxlength="48" placeholder="例如：备用机" required></label>'
                   '<button>添加手机</button></form></div>')
        return (f'<section class="paper" id="managed-devices"><header class="section-head"><h2>设备管理</h2>'
                '<span>约每 2 分钟检查连通性</span></header>' + add + data +
                '<ul class="entries" id="devices">' + ("".join(rows) or '<li class="empty">还没有设备</li>') + '</ul></section>')

    def dashboard(self, csrf, invite=None, profile=None, fixed_link=None, cert_prompt=None):
        default_cert_prompt = cert_prompt or ai_prompts.CERTIFICATE
        if not cert_prompt and self.server.cli_bundle:
            default_cert_prompt = ai_prompts.certificate_for(
                self.s.c.origin + "/join", bundle=self.server.cli_bundle,
                public_http=self.s.c.allow_insecure_public_http,
            )
        settings = self.s.store.settings()
        configured = self.s.devices
        rows = self.s.store.grants()
        active, errors = self.s.connection_status()
        invite_html = ""
        if invite:
            invite_html = f'<p class="notice">邀请已生成，15 分钟有效，只能使用一次。</p><label>发送给对方<input value="{e(invite)}" readonly data-copy></label>'
        pending, approved = [], []
        for r in rows:
            ident, name = r["id"], e(r["name"])
            device = configured.get(r["device"])
            detail = f'{e(device.label if device else r["device"])} · {e(when(r["updated"]))}'
            native = r["fingerprint"].startswith("ADB-SHA256:")
            if native:
                detail += " · ADB 连接申请" if r["discovered"] else " · 公网原生 ADB"
            if r["source"]:
                detail += f' · 申请 IP {e(r["source"])}'
            fp = f'<code class="fingerprint">{e(r["fingerprint"])}</code>'
            if r["state"] == "pending":
                if native:
                    fp += (f'<details><summary>核对 ADB 公钥</summary><label>仅供核对的公钥'
                           f'<input readonly value="{e(r["public_key"])}" data-copy></label></details>')
                if r["fixed"]:
                    actions = button("approved", csrf, "批准该手机", ident=ident)
                    detail += " · 目标已锁定"
                else:
                    eligible = self.s.public_ports() if native else self.s.available_devices()
                    choices = "".join(f'<option value="{e(d.id)}" {"selected" if d.id == r["device"] else ""}>'
                                      f'{e(d.label)}</option>' for d in configured.values() if d.id in eligible)
                    actions = (f'<form method="post" action="/action">{hidden("csrf", csrf)}{hidden("action", "approved")}'
                               f'{hidden("id", ident)}<label>授权手机<select name="device" required>'
                               '<option value="">请选择</option>' + choices + '</select></label>'
                               '<button>同意长期访问</button></form>')
                actions += button("rejected", csrf, "拒绝", ident=ident)
                pending.append(f'<li><div><strong>{name}</strong><p>{detail}</p>{fp}</div><div class="row-actions">{actions}</div></li>')
            elif r["state"] == "approved":
                cnt = active.get(str(ident), 0)
                label = f"{cnt} 条连接" if str(ident) in active else ("通道错误" if ident in errors else "入口未开")
                revoke = button("revoked", csrf, "踢出并撤销", ident=ident, danger=True)
                alias = r["alias"]
                title = e(alias) if alias else name
                original = f"<p>原申请名：{name}</p>" if alias else ""
                rename = (
                    f'<details><summary>编辑别名</summary><form method="post" action="/action">'
                    f'{hidden("csrf", csrf)}{hidden("action", "grant-alias")}{hidden("id", ident)}'
                    f'<label>访客别名<input name="alias" value="{e(alias)}" maxlength="60" '
                    'placeholder="留空保存可清除" autocomplete="off"></label>'
                    '<button type="submit">保存别名</button></form></details>'
                )
                approved.append(f'<li><div><strong>{title}</strong>{original}<p>{detail}</p>{fp}{rename}</div>'
                                f'<div class="row-actions"><span class="badge {"on" if cnt > 0 else ""}" data-grant="{ident}">{e(label)}</span>{revoke}</div></li>')
        devices = "".join(f'<option value="{e(d.id)}">{e(d.label)}</option>' for d in configured.values()
                          if d.id not in self.s.paused_devices)
        health = self.s.device_status()
        link = self.s.c.origin + "/join"
        public_link = f'<label>通用申请链接（申请人选手机）<input value="{e(link)}" readonly data-copy></label>'
        if fixed_link:
            public_link += f'<label>固定申请链接：{e(fixed_link[0])}<input value="{e(fixed_link[1])}" readonly data-copy></label>'
        if self.control_available():
            hero_control = '<a class="control-link" href="/control">网页控制</a>'
            control_link = ""
        elif self.s.c.control and (port := self.s.c.control.private_web_port):
            hero_control = ""
            cmd = f"ssh -N -L {port}:127.0.0.1:{port} 管理员@{urlsplit(self.s.c.origin).hostname}"
            control_link = (f'<details><summary>网页控制</summary><p>先用现有 SSH 建立本地转发，'
                            f'再打开私有控制台登录：<a href="http://127.0.0.1:{port}/control">打开网页控制</a></p>'
                            f'<pre>{e(cmd)}</pre></details>')
        else:
            hero_control = ""
            control_link = '<p class="hint"><strong>网页控制</strong> · 尚未配置服务器 ADB 和私有管理入口。</p>'
        pending_html = "".join(pending) or '<li class="empty">暂无待审批。把申请链接或邀请发给要接入的人。</li>'
        granted_html = "".join(approved) or '<li class="empty">暂无长期授权。批准后的用户和在线连接会出现在这里。</li>'
        banner = notices("访问策略未生效，所有连接已断开", True) if self.s.fault else ""
        body = f"""<section class="hero">
        <div><p class="kicker">Android 远程访问</p><h1>谁可以连这台手机？</h1>
        <p>批准可信的访客，用自己的 ADB 连接；需要时立即切断访问。</p>
        <div class="hero-actions row-actions">{hero_control}<a class="control-link" href="/audit">操作记录</a></div></div>
        <div class="hero-status"><span class="badge {'on' if settings["enabled"] else ''}">{'远程入口开启' if settings["enabled"] else '远程入口关闭'}</span>
        <strong data-total>{sum(active.values())}</strong><span>条活动 TCP 连接</span></div></section>
        {banner}<div class="layout"><aside class="paper controls"><h2>接入控制</h2>
        {toggle(csrf, "enabled", "远程总开关", settings["enabled"], "关闭时立即断开全部连接；保留已批准名单。")}
        {toggle(csrf, "intake", "接受新申请", settings["intake"], "关闭后停止自主提交，未用邀请作废；不影响已批准访客。")}
        {public_link}
        <p><a href="/#ai-prompts">AI 接入提示词</a></p>
        {control_link}
        <form method="post" action="/action">{hidden("action","invite")}{hidden("csrf",csrf)}
        <label>邀请访问指定手机<select name="device" required><option value="">请选择手机</option>{devices}</select></label>
        <button {'disabled' if not settings["intake"] or not devices else ''}>生成邀请</button></form>{invite_html}
        {button("logout", csrf, "退出控制台")}</aside>
        <div class="main-column">
        {self.device_section(csrf, profile, health, configured, settings["enabled"] and not self.s.fault)}
        <details class="paper" id="ai-prompts"{' open' if cert_prompt else ''}><summary>AI 接入提示词</summary>
        <p class="hint">设备行的提示词会填入地址。证书 CLI 仍需要执行端已有证书与服务器 CA；不在聊天里粘贴私钥。</p>
        <label>原生 ADB<textarea rows="5" readonly data-copy data-copy-label="复制原生 ADB 提示词">{e(ai_prompts.NATIVE)}</textarea></label>
        <label>证书 CLI<textarea rows="7" readonly data-copy data-copy-label="复制证书 CLI 提示词">{e(default_cert_prompt)}</textarea></label>
        </details>
        <section class="paper" id="requests" data-pending-count="{len(pending)}"><header class="section-head"><h2>待审批</h2><div class="row-actions"><span>{len(pending)} 人</span><button type="button" class="ghost" data-refresh-requests>刷新审批</button></div></header><p class="notice pending-alert" data-pending-alert hidden></p><ul class="entries">{pending_html}</ul></section>
        <section class="paper" id="grants"><header class="section-head"><h2>已授权访客</h2><span>{len(approved)} 人</span></header><ul class="entries">{granted_html}</ul></section>
        </div></div>"""
        self.send(page("控制台", body, admin=True))
