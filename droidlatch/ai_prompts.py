NATIVE = """使用原生 ADB 连接我的 DroidLatch 设备。
设备地址：<网关地址>:<设备端口>
先运行 adb connect <设备地址>。若首次连接还未获批，通知我去网页审批，确认后再运行同一条命令。
运行 adb -s <设备地址> get-state。显示 device 表示连接成功。
"""

CERTIFICATE = """在 DroidLatch 项目目录使用证书 CLI 连接我的设备。
1. 只提交公有证书：python -m droidlatch cert-apply --join "<申请链接>" --name "<申请名称>" --cert "<客户端证书路径>"
2. 运行 python -m droidlatch cert-status。若 pending，等我去管理页审批，不重复提交。
3. 获批且 ready 为 true 后，运行 python -m droidlatch cert-connect --cert "<客户端证书路径>" --key "<本地私钥路径>" --ca "<服务器CA路径>"，保持中继运行。
4. 在同一台机器的另一个终端运行 adb connect 127.0.0.1:15555，再运行 adb -s 127.0.0.1:15555 get-state 确认。
若是公网 HTTP 开发管理页，三条证书 CLI 命令须显式加 --allow-http。
"""


def native_for(host, port):
    return NATIVE.replace("<网关地址>:<设备端口>", f"{host}:{port}").replace("<设备地址>", f"{host}:{port}")


def certificate_for(join_url, *, public_http=False, bundle=None):
    if bundle:
        return hosted_certificate(join_url, bundle, public_http=public_http)
    prompt = CERTIFICATE.replace("<申请链接>", join_url).replace("<申请名称>", "AI 连接")
    if public_http:
        prompt = (prompt.replace('--cert "<客户端证书路径>"', '--cert "<客户端证书路径>" --allow-http', 1)
                  .replace("droidlatch cert-status。", "droidlatch cert-status --allow-http。")
                  .replace('--ca "<服务器CA路径>"', '--ca "<服务器CA路径>" --allow-http'))
    return prompt.rstrip()+"\n"

def hosted_certificate(join_url, bundle, *, public_http=False):
    from urllib.parse import urlsplit

    parts = urlsplit(join_url)
    url = f"{parts.scheme}://{parts.netloc}{bundle.path}"
    opt = " --allow-http" if public_http else ""
    device = ' --device "<设备 ID>"' if not (parts.query or parts.fragment) else ""
    return f"""使用服务器版 DroidLatch 证书 CLI。需要 Python 3.11+ 与官方 adb，不需要 Git 或 pip。
1. 下载并核对完整 SHA-256。HTTP 下载时，从管理员可信消息核对校验值；不一致就停止：
curl -fS -o DroidLatch-CLI.zip "{url}"
python -c "import hashlib,pathlib,sys; sys.exit(0 if hashlib.sha256(pathlib.Path('DroidLatch-CLI.zip').read_bytes()).hexdigest() == '{bundle.sha256}' else 'SHA-256 mismatch')"
校验成功后解压：python -m zipfile -e DroidLatch-CLI.zip .
2. 已有回执和当时使用的证书及私钥，就复用，不重复申请。新访客在执行环境生成自己的客户端证书和私钥，只提交公有证书：
python droidlatch-cli.pyz cert-apply --join "{join_url}" --name "AI 连接" --cert "<客户端证书路径>"{device}{opt}
3. 查询：python droidlatch-cli.pyz cert-status{opt}。pending 时通知我审批。approved 且 ready 为 true 后启动并保持中继：
python droidlatch-cli.pyz cert-connect --cert "<客户端证书路径>" --key "<本地私钥路径>" --ca server-ca.crt{opt}
4. 在同一台机器的另一个终端执行 adb connect 127.0.0.1:15555，再执行 adb -s 127.0.0.1:15555 get-state。仅 device 表示接通。
不在默认回执目录时，对相关子命令统一加 --receipt-file。保留 TLS 校验；--allow-http 只用于管理网页。不要发送私钥或回执。
"""
