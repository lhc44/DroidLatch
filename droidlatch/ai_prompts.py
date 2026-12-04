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


def certificate_for(join_url, *, public_http=False):
    prompt = CERTIFICATE.replace("<申请链接>", join_url).replace("<申请名称>", "AI 连接")
    if public_http:
        prompt = (prompt.replace('--cert "<客户端证书路径>"', '--cert "<客户端证书路径>" --allow-http', 1)
                  .replace("droidlatch cert-status。", "droidlatch cert-status --allow-http。")
                  .replace('--ca "<服务器CA路径>"', '--ca "<服务器CA路径>" --allow-http'))
    return prompt.rstrip()+"\n"
