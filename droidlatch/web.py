from datetime import datetime
from html import escape
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
import json
import logging
from pathlib import Path
import secrets
import threading
from urllib.parse import parse_qs, urlsplit

from .store import PolicyError


ASSETS = Path(__file__).parent / "assets"
STATUSES = {"pending": "待审批", "approved": "长期授权", "rejected": "已拒绝", "revoked": "已撤销"}
AUDIT = {
    "requested": "收到申请", "approved": "同意长期访问", "revoked": "踢出并撤销",
    "rejected": "拒绝申请", "intake_on": "打开接收申请", "intake_off": "停止接收申请",
    "enabled_on": "打开远程访问", "enabled_off": "关闭远程访问", "invite_created": "创建邀请",
    "phone_input": "网页手机操作",
    "device-add": "添加设备", "device-rotate": "更换设备配置", "device-pause": "停用设备",
    "device-resume": "恢复设备", "device-remove": "删除设备",
}
e = lambda value: escape(str(value), quote=True)
DEVICE_STATES = {"unknown": "等待首次检查", "online": "ADB 可达", "offline": "ADB 不可达"}


def when(ts):
    return datetime.fromtimestamp(ts).astimezone().strftime("%m-%d %H:%M")


def hidden(key, value):
    return f'<input type="hidden" name="{e(key)}" value="{e(value)}">'


def page(title, body, admin=False):
    badge = '<span class="mark" aria-hidden="true"><b></b></span>'
    header = f'<a class="brand" href="{"/" if admin else "/join"}">{badge}DroidLatch</a>'
    menu = '<a href="#requests">审批</a><a href="#grants">授权</a><a href="#audit">记录</a>' if admin else ""
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <title>{e(title)} · DroidLatch</title><link rel="stylesheet" href="/assets/style.css">
    <script src="/assets/ui.js" defer></script></head>
    <body><header class="top">{header}<nav>{menu}</nav></header>
    <main class="{'dashboard' if admin else 'standalone'}">{body}</main>
    <footer>自托管 Android 访问网关 <span>·</span> DroidLatch</footer></body></html>"""


def notices(msg, error=False):
    return f'<p class="notice {"error" if error else ""}" role="{"alert" if error else "status"}">{e(msg)}</p>' if msg else ""


def button(action, csrf, label, *, ident=None, value=None, danger=False):
    warning = {"revoked": "撤销后此人的现有连接会立即断开，必须重新申请。",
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
    operation = "关闭" if enabled else "开启"
    action = button(key, csrf, operation, value=0 if enabled else 1, danger=enabled and key == "enabled")
    return f"""<section class="switch"><div><h3>{e(name)}</h3><p>{e(detail)}</p></div>
    <div class="switch-actions"><span class="badge {'on' if enabled else ''}">{'开启' if enabled else '关闭'}</span>{action}</div></section>"""


class Web(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, service):
        self.s = service
        self.slots = threading.BoundedSemaphore(32)
        super().__init__(("127.0.0.1", service.c.port), Handler)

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

    def log_message(self, _fmt, *_args):
        # Never log invite/receipt values, passwords or request bodies.
        pass

    def send(self, body, status=200, kind="text/html; charset=utf-8", hdr=None):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        for k, v in {
            "Content-Type": kind, "Content-Length": str(len(data)), "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; "
                                       "img-src 'self' blob:; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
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
        insecure = self.s.c.insecure_local or self.s.c.allow_insecure_public_http
        secure = "" if insecure else "; Secure"
        name = "dl_session" if insecure else "__Host-dl"
        return f"{name}={token}; Path=/; Max-Age={age}; HttpOnly; SameSite=Strict{secure}"

    def session(self):
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
            insecure = self.s.c.insecure_local or self.s.c.allow_insecure_public_http
            name = "dl_session" if insecure else "__Host-dl"
            return cookie[name].value if name in cookie else ""
        except CookieError:
            return ""

    def rate(self, name, burst, window):
        # Production Caddy overwrites this header; direct service is loopback-only.
        candidate = self.headers.get("X-DroidLatch-Client", self.client_address[0])
        try:
            source = str(ip_address(candidate))
        except ValueError:
            source = self.client_address[0]
        return self.s.sessions.allow(name + ":" + source, burst, window)

    def control_available(self):
        return (self.s.control is not None and not self.s.c.allow_insecure_public_http
                and self.headers.get("Host", "") == urlsplit(self.s.c.origin).netloc)

    def control_device(self, ident):
        device = self.s.devices.get(ident)
        if not device:
            raise PolicyError("未知设备")
        return device

    def do_GET(self):
        path = self.path.partition("?")[0]
        if path == "/healthz":
            return self.json({"ok": not self.s.fault}, 503 if self.s.fault else 200)
        if path in ("/assets/style.css", "/assets/ui.js", "/assets/control.js"):
            file = ASSETS / path.rsplit("/", 1)[1]
            return self.send(file.read_bytes(), kind="text/css; charset=utf-8" if path.endswith(".css")
                             else "application/javascript; charset=utf-8")
        if path == "/join":
            return self.join_form()
        if path == "/receipt":
            return self.receipt_form()
        csrf = self.s.sessions.get(self.session())
        if path in ("/control", "/control/screen"):
            if not self.control_available():
                return self.fail(404, "当前入口未启用手机控制")
            if not csrf:
                return self.json({"error": "请先登录控制台"}, 401)
            if path == "/control":
                return self.control_page(csrf)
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
            counts, errors = self.s.gate.snapshot()
            return self.json({"connections": counts, "errors": list(errors), "enabled": self.s.store.settings()["enabled"],
                              "devices": self.s.monitor.snapshot()})
        if path in ("/", "/login"):
            return self.dashboard(csrf) if csrf else self.login_form()
        return self.fail(404, "页面不存在")

    def read_form(self):
        if self.headers.get("Origin", "") != self.s.c.origin:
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
        try:
            args = self.read_form()
            if path == "/login":
                if not self.rate("login", 8, 180):
                    return self.login_form("登录尝试过多，稍后再试", 429)
                token = self.s.login(args.get("password", ""))
                if not token:
                    return self.login_form("管理员口令不匹配", 401)
                return self.send("", HTTPStatus.SEE_OTHER, hdr={"Location": "/", "Set-Cookie": self.cookie(token)})
            if path == "/join":
                if not self.rate("join", 12, 120):
                    return self.fail(429, "申请过于频繁")
                invite = args.get("invite", "").strip()
                target = self.s.c.self_service_device
                if not invite and target and not self.s.sessions.allow("public-join", 48, 60):
                    return self.fail(429, "申请队列繁忙，请稍后再试")
                receipt = self.s.store.apply(invite, args.get("name", ""), args.get("key", ""),
                                             tls=self.s.relay is not None, self_service_device=target)
                return self.receipt_form(receipt)
            if path == "/receipt":
                if not self.rate("receipt", 60, 60):
                    return self.fail(429, "查询过于频繁")
                return self.receipt_form(args.get("receipt", ""))
            if path == "/control/input":
                if not self.control_available():
                    return self.json({"error": "当前入口未启用手机控制"}, 404)
                csrf = self.s.sessions.get(self.session())
                if not csrf or not secrets.compare_digest(csrf.encode(), args.get("csrf", "").encode()):
                    return self.json({"error": "会话失效或来源不符"}, 403)
                if not self.rate("phone-input", 60, 60):
                    return self.json({"error": "操作过于频繁"}, 429)
                device = self.control_device(args.get("device"))
                self.s.control.input(device, args)
                self.s.store.event("phone_input", f"{device.id}:{args['operation']}")
                return self.json({"ok": True})
            if path != "/action":
                return self.fail(404, "页面不存在")
            token = self.session()
            csrf = self.s.sessions.get(token)
            if not csrf or not secrets.compare_digest(csrf.encode(), args.get("csrf", "").encode()):
                return self.fail(403, "会话失效或表单已过期，请重新登录")
            action = args.get("action")
            if action == "logout":
                self.s.sessions.close(token)
                return self.send("", 303, hdr={"Location": "/", "Set-Cookie": self.cookie("", age=0)})
            result = self.s.mutate(action, args)
            if isinstance(result, dict):
                return self.dashboard(csrf, profile=result)
            if result:
                return self.dashboard(csrf, invite=self.s.c.origin + "/join#" + result)
            if action and action.startswith("device-"):
                return self.send("", 303, hdr={"Location": "/#managed-devices"})
            return self.send("", 303, hdr={"Location": "/#requests" if action in ("approved", "rejected") else "/"})
        except PolicyError as ex:
            # POST validation errors are safe to show; no user content is interpolated unescaped.
            if path == "/join":
                return self.join_form(str(ex), 400)
            if path == "/control/input":
                return self.json({"error": str(ex)}, 400)
            return self.fail(400, str(ex))
        except (OSError, RuntimeError):
            logging.error("Request failed while applying local state")
            return self.fail(503, "服务暂时不可用，请联系管理员")

    def login_form(self, message="", status=200):
        transport = notices("当前是公网 HTTP，口令和会话在传输时未加密。", True) if self.s.c.allow_insecure_public_http else ""
        self.send(page("控制台登录", f"""<section class="paper narrow">
        <p class="kicker">管理控制台</p><h1>访问控制台</h1><p>审批远程调试、查看连接，并随时收回权限。</p>
        {transport}{notices(message, True)}<form method="post" action="/login">
        <label>管理员口令<input type="password" name="password" autocomplete="current-password" required maxlength="256"></label>
        <button>登录</button></form></section>"""), status)

    def join_form(self, message="", status=200):
        if not self.s.store.settings()["intake"]:
            return self.send(page("请求访问", f'<section class="paper narrow"><h1>暂不接受新申请</h1>'
                                  f'{notices(message, True)}<p>请联系管理员开启申请。已提交的申请仍可查询。</p>'
                                  '<a href="/receipt">查询申请状态</a></section>'), status)
        public = self.s.c.self_service_device is not None
        if self.s.relay:
            description = "提交你的公开客户端证书。管理员同意后，你可以用 ADB 连接。"
        else:
            description = "提交你的 SSH 公钥。管理员同意后，你可以用 ADB 连接。"
        credential = ('<label>客户端证书（PEM）<textarea name="key" required maxlength="10000" rows="5" '
                      'placeholder="-----BEGIN CERTIFICATE-----"></textarea></label>'
                      '<p class="hint">只提交客户端证书，不要提交私钥或密码。</p>' if self.s.relay else
                      '<label>SSH 公钥<textarea name="key" required maxlength="10000" rows="5" '
                      'placeholder="ssh-ed25519 AAAA…"></textarea></label>'
                      '<p class="hint">只提交公钥（通常是 .pub 文件）；不要提交私钥或服务器密码。</p>')
        self.send(page("请求访问", f"""<section class="paper narrow">
        <p class="kicker">DroidLatch</p><h1>请求远程访问</h1><p>{description}</p>
        {notices(message, True)}<form method="post" action="/join">
        <label>邀请代码{'（如有）' if public else ''}<input name="invite" data-fragment maxlength="60" autocomplete="off" {'' if public else 'required'}></label>
        <label>显示名称<input name="name" maxlength="48" autocomplete="nickname" required></label>
        {credential}
        <button>提交申请</button></form></section>"""), status)

    def control_page(self, csrf):
        options = "".join(f'<option value="{e(d.id)}">{e(d.label)}</option>' for d in self.s.devices.values())
        self.send(page("手机控制", f"""<section class="paper phone-panel" data-phone-control data-csrf="{e(csrf)}">
        <div><p class="kicker">管理员 · 按需截图</p><h1>手机控制</h1>
        <p>打开远程总开关后可操作。不会持续录屏；点图点击、拖动画面滑动。</p>
        <label>手机<select data-phone-device>{options}</select></label>
        <div class="row-actions"><button type="button" data-refresh-screen>刷新截图</button>
        <button type="button" class="ghost" data-phone-key="wake">唤醒</button>
        <button type="button" class="ghost" data-phone-key="back">返回</button>
        <button type="button" class="ghost" data-phone-key="home">主页</button></div>
        <p role="status" data-phone-status>点击「刷新截图」读取手机画面。</p><a href="/">返回控制台</a></div>
        <div class="phone-screen"><img data-phone-image alt="当前手机截图" hidden></div>
        </section><script src="/assets/control.js" defer></script>""", admin=True))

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
                counts, errors = self.s.gate.snapshot()
                port = row["port"]
                if enabled and port and str(row["id"]) in counts:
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

    def managed_section(self, csrf, profile, health):
        if not self.s.managed:
            return ""
        rows = []
        for item in self.s.managed.cards():
            ident = item["id"]
            state = DEVICE_STATES[health.get(ident, {}).get("state", "unknown")] if item["enabled"] else "已停用"
            toggle = button("device-pause" if item["enabled"] else "device-resume", csrf,
                            "停用" if item["enabled"] else "恢复", ident=ident)
            rotate = button("device-rotate", csrf, "更换配置", ident=ident)
            remove = button("device-remove", csrf, "删除设备", ident=ident, danger=True) if not item["enabled"] else ""
            rows.append(f'<li><div><strong>{e(item["label"])}</strong><p>{e(ident)} · {e(state)}</p></div>'
                        f'<div class="row-actions">{toggle}{rotate}{remove}</div></li>')
        data = ""
        if profile:
            data = (f'<div class="controls"><p class="notice">配置只在这次操作显示。含这台手机的专用凭据，请只发给机主。</p>'
                    f'<label>APK 服务器地址<input value="{e(self.s.managed.c.host)}" readonly data-copy data-copy-label="复制服务器"></label>'
                    f'<label>设备配置 JSON<input value="{e(profile["profile"])}" readonly data-copy data-copy-label="复制配置 JSON"></label>'
                    '<p>粘贴到现有 APK，开启 Android 无线调试，本机连接端口留空自动发现。</p></div>')
        warning = ('<p class="hint">当前网页使用公网 HTTP，专用配置在传输时未加密。请只在可信网络获取；如需换配置，旧配置会自动作废。</p>'
                   if self.s.c.allow_insecure_public_http else "")
        return (f'<section class="paper" id="managed-devices"><header class="section-head"><h2>设备管理</h2>'
                f'<span>Android 11+ 桥接 APK</span></header><div class="controls">{warning}'
                f'<form method="post" action="/action">{hidden("csrf",csrf)}{hidden("action","device-add")}'
                '<label>新手机名称<input name="label" maxlength="48" placeholder="例如：备用机" required></label>'
                '<button>添加手机</button></form></div>' + data +
                '<ul class="entries">' + ("".join(rows) or '<li class="empty">还没有通过网页添加的手机</li>') + '</ul></section>')

    def dashboard(self, csrf, invite=None, profile=None):
        settings = self.s.store.settings()
        configured = self.s.devices
        rows = self.s.store.grants()
        active, errors = self.s.gate.snapshot()
        invite_html = ""
        if invite:
            invite_html = f'<p class="notice">邀请已生成，15 分钟有效，只能使用一次。</p><label>发送给对方<input value="{e(invite)}" readonly data-copy></label>'
        pending, approved = [], []
        for r in rows:
            ident, name = r["id"], e(r["name"])
            device = configured.get(r["device"])
            detail = f'{e(device.label if device else r["device"])} · {e(when(r["updated"]))}'
            fp = f'<code class="fingerprint">{e(r["fingerprint"])}</code>'
            if r["state"] == "pending":
                actions = button("approved", csrf, "同意长期访问", ident=ident) + button("rejected", csrf, "拒绝", ident=ident)
                pending.append(f'<li><div><strong>{name}</strong><p>{detail}</p>{fp}</div><div class="row-actions">{actions}</div></li>')
            elif r["state"] == "approved":
                cnt = active.get(str(ident), 0)
                label = f"{cnt} 条连接" if str(ident) in active else ("通道错误" if ident in errors else "入口未开")
                revoke = button("revoked", csrf, "踢出并撤销", ident=ident, danger=True)
                approved.append(f'<li><div><strong>{name}</strong><p>{detail}</p>{fp}</div>'
                                f'<div class="row-actions"><span class="badge" data-grant="{ident}">{e(label)}</span>{revoke}</div></li>')
        devices = "".join(f'<option value="{e(d.id)}">{e(d.label)}</option>' for d in configured.values())
        health = self.s.monitor.snapshot()
        for ident in configured:
            health.setdefault(ident, {"state": "unknown", "last_seen": None})
        device_status = "".join(
            f'<li data-device="{e(d.id)}"><div><strong>{e(d.label)}</strong>'
            f'<p>最近连通：<time data-seen data-epoch="{health[d.id]["last_seen"] or 0}">'
            f'{e(when(health[d.id]["last_seen"])) if health[d.id]["last_seen"] else "无记录"}</time></p></div>'
            f'<span class="badge {"on" if health[d.id]["state"] == "online" else ""}" data-device-state>'
            f'{DEVICE_STATES[health[d.id]["state"]]}</span></li>' for d in configured.values()
        )
        logs = "".join(f'<li><time>{e(when(r["at"]))}</time><strong>{e(AUDIT.get(r["event"],r["event"]))}</strong>'
                       f'<span>{e(r["subject"])}</span></li>' for r in self.s.store.audit())
        if not logs:
            logs = '<li class="empty">暂无记录。开启入口或者生成邀请后，操作会显示在这里。</li>'
        public_link = ""
        if self.s.c.self_service_device:
            link = self.s.c.origin + "/join"
            public_link = f'<label>固定申请链接<input value="{e(link)}" readonly data-copy></label>'
        control_link = '<p><a href="/control">控制手机</a></p>' if self.control_available() else ""
        pending_html = "".join(pending) or '<li class="empty">暂无待审批。把申请链接或邀请发给要接入的人。</li>'
        granted_html = "".join(approved) or '<li class="empty">暂无长期授权。批准后的用户和在线连接会出现在这里。</li>'
        banner = notices("访问策略未生效，所有连接已断开", True) if self.s.fault else ""
        body = f"""<section class="hero">
        <div><p class="kicker">Android 远程访问</p><h1>谁可以连这台手机？</h1>
        <p>批准可信的访客，用自己的 ADB 连接；需要时立即切断访问。</p></div>
        <div class="hero-status"><span class="badge {'on' if settings["enabled"] else ''}">{'远程入口开启' if settings["enabled"] else '远程入口关闭'}</span>
        <strong data-total>{sum(active.values())}</strong><span>条活动 TCP 连接</span></div></section>
        {banner}<div class="layout"><aside class="paper controls"><h2>接入控制</h2>
        {toggle(csrf, "enabled", "远程总开关", settings["enabled"], "关闭时立即断开全部连接；保留已批准名单。")}
        {toggle(csrf, "intake", "接受新申请", settings["intake"], "关闭后停止自主提交，未用邀请作废；不影响已批准访客。")}
        {public_link}
        {control_link}
        <form method="post" action="/action">{hidden("action","invite")}{hidden("csrf",csrf)}
        <label>邀请访问指定手机<select name="device">{devices}</select></label>
        <button {'disabled' if not settings["intake"] else ''}>生成邀请</button></form>{invite_html}
        {button("logout", csrf, "退出控制台")}</aside>
        <div class="main-column">
        {self.managed_section(csrf, profile, health)}
        <section class="paper" id="devices"><header class="section-head"><h2>手机状态</h2><span>约每 2 分钟检查</span></header><ul class="entries">{device_status}</ul></section>
        <section class="paper" id="requests"><header class="section-head"><h2>待审批</h2><span>{len(pending)} 人</span></header><ul class="entries">{pending_html}</ul></section>
        <section class="paper" id="grants"><header class="section-head"><h2>已授权访客</h2><span>{len(approved)} 人</span></header><ul class="entries">{granted_html}</ul></section>
        <section class="paper" id="audit"><header class="section-head"><h2>操作记录</h2></header><ul class="audit">{logs}</ul></section>
        </div></div>"""
        self.send(page("控制台", body, admin=True))
