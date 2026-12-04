"""Certificate enrollment and receipt lookup over the existing visitor form endpoints."""
import argparse
from html.parser import HTMLParser
from ipaddress import ip_address
import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .relay import run_client
from .store import tls_certificate

TOKEN = re.compile(r"[A-Za-z0-9_-]{36,56}")
JOIN_TOKEN = re.compile(r"[A-Za-z0-9_-]{30,60}")
RELAY = re.compile(
    r"python -m droidlatch relay-client --host ([A-Za-z0-9.-]{1,252}) --port ([0-9]{1,5}) "
    r"--grant ([0-9]{1,19}) --ca server-ca\.crt --cert client\.crt --key client\.key"
)
STATES = {"待审批": "pending", "已拒绝": "rejected", "已撤销": "revoked",
          "长期授权": "approved", "expired": "expired"}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ReceiptPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.field = None
        self.state = None
        self.relay = None
        self.tokens = []
        self.part = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input" and attrs.get("name") == "receipt":
            self.tokens.append(attrs.get("value", ""))
        if tag in ("pre", "h2"):
            self.field, self.part = tag, []

    def handle_data(self, data):
        if self.field and len(self.part) < 64:
            self.part.append(data)

    def handle_endtag(self, tag):
        if tag != self.field:
            return
        value = "".join(self.part).strip()
        if tag == "h2" and value in STATES:
            self.state = STATES[value]
        if tag == "pre" and (m := RELAY.fullmatch(value)):
            host, port, grant = m.groups()
            if 1 <= int(port) <= 65535 and 0 < int(grant) < 2**63:
                self.relay = (host, int(port), int(grant))
        self.field = None


def visitor_origin(url, allow_http):
    p = urlsplit(url)
    if not p.hostname or p.username is not None or p.scheme not in ("http", "https"):
        raise ValueError("请提供不带账户信息的 HTTP(S) 地址")
    if p.port is not None and not 1 <= p.port <= 65535:
        raise ValueError("网页端口不正确")
    loopback = p.hostname == "localhost"
    try:
        loopback = loopback or ip_address(p.hostname).is_loopback
    except ValueError:
        pass
    if p.scheme == "http" and not loopback and not allow_http:
        raise ValueError("公网建议使用 HTTPS。明文开发环境需显式传 --allow-http")
    return f"{p.scheme}://{p.netloc}"


def request(origin, path, data):
    req = Request(origin + path, urlencode(data).encode("ascii"),
                  {"Origin": origin, "Content-Type": "application/x-www-form-urlencoded"})
    try:
        with build_opener(NoRedirect()).open(req, timeout=10) as resp:
            if resp.headers.get_content_type() != "text/html":
                raise ValueError("不是兼容的 DroidLatch 申请页")
            raw = resp.read(131073)
    except HTTPError as err:
        with err:
            raise ValueError(f"DroidLatch 返回 HTTP {err.code}；检查申请开关、链接、证书和限流") from None
    except (OSError, URLError):
        raise ValueError("无法连接 DroidLatch 网页；检查 URL、网络或服务器证书") from None
    if len(raw) > 131072:
        raise ValueError("申请页响应过大")
    page = ReceiptPage()
    page.feed(raw.decode("utf-8"))
    if not page.state or len(page.tokens) != 1 or not TOKEN.fullmatch(page.tokens[0] or ""):
        raise ValueError("未收到有效回执；检查申请链接或服务端审批状态")
    return page


def write_receipt(path, origin, token):
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"origin": origin, "receipt": token}, f)


def load_receipt(path, allow_http):
    with path.open(encoding="utf-8") as f:
        doc = json.loads(f.read(4096))
    if not isinstance(doc, dict):
        raise ValueError("回执文件格式不正确")
    url, token = doc.get("origin"), doc.get("receipt")
    if not isinstance(url, str) or not isinstance(token, str) or not TOKEN.fullmatch(token):
        raise ValueError("回执文件格式不正确")
    origin = visitor_origin(url, allow_http)
    if origin != url:
        raise ValueError("回执中的网页地址格式不正确")
    return origin, token


def register(subs):
    p = subs.add_parser("cert-apply", help="通过 CLI 提交 mTLS 公有证书申请")
    p.add_argument("--join", required=True, help="管理员提供的 /join 固定链接、邀请码链接或通用 URL")
    p.add_argument("--name", required=True)
    p.add_argument("--device", help="使用通用申请页时指定管理员提供的设备 ID")
    p.add_argument("--cert", type=Path, required=True, help="仅客户端公有证书 PEM")
    for mode in ("cert-status", "cert-connect"):
        q = subs.add_parser(mode, help="查询证书审批状态" if mode == "cert-status" else "按获批回执启动本地中继")
        if mode == "cert-connect":
            for field in ("cert", "key", "ca"):
                q.add_argument("--" + field, required=True, type=Path)
            q.add_argument("--local-port", default=15555, type=int)
    for mode in ("cert-apply", "cert-status", "cert-connect"):
        q = subs.choices[mode]
        q.add_argument("--receipt-file", type=Path, default=Path("droidlatch-receipt.json"))
        q.add_argument("--allow-http", action="store_true", help="允许明文 HTTP 网页（仅开发环境）")


def execute(args):
    if args.mode == "cert-apply":
        path = args.receipt_file
        if path.exists():
            raise ValueError("回执文件已存在。查询已有申请，或为新申请指定不同文件")
        p = urlsplit(args.join)
        origin = visitor_origin(args.join, args.allow_http)
        query = parse_qs(p.query, keep_blank_values=True, max_num_fields=1)
        if p.path != "/join" or (query and set(query) != {"scope"}):
            raise ValueError("请填写管理员提供的 /join 申请链接")
        scope = query.get("scope", [""])[0]
        if any(token and not JOIN_TOKEN.fullmatch(token) for token in (scope, p.fragment)):
            raise ValueError("固定申请码或邀请码格式不正确")
        if sum(map(bool, (scope, p.fragment, args.device))) != 1:
            raise ValueError("使用固定链接、邀请链接，或用 --device 指定目标设备 ID（三选一）")
        with args.cert.open(encoding="ascii") as f:
            cert, _ = tls_certificate(f.read(10001))
        page = request(origin, "/join", {"name": args.name, "key": cert, "method": "relay",
                                         "scope": scope, "invite": p.fragment, "device": args.device or ""})
        write_receipt(path, origin, page.tokens[0])
    else:
        origin, token = load_receipt(args.receipt_file, args.allow_http)
        page = request(origin, "/receipt", {"receipt": token})
        if page.tokens[0] != token:
            raise ValueError("返回的回执与本地文件不匹配")
        if args.mode == "cert-connect":
            if page.state != "approved" or not page.relay:
                print(json.dumps({"status": page.state, "ready": False}))
                return 2
            if not 1024 <= args.local_port <= 65535:
                raise ValueError("本地监听端口须在 1024–65535 之间")
            print(f"在同一执行器的另一个终端运行 adb connect 127.0.0.1:{args.local_port}", flush=True)
            try:
                run_client(*page.relay, args.local_port, args.cert, args.key, args.ca)
            except KeyboardInterrupt:
                pass
            return 0
    print(json.dumps({"status": page.state, "ready": page.state == "approved" and bool(page.relay)}))
    return 0
