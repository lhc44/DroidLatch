# AI 接入：两套可复制的连接提示词

让 AI 在实际能运行命令的执行环境操作。原生 ADB 需要 Android Platform-Tools；证书模式另需 Python 3.11+ 和本仓库的代码。把占位符换成实际值。管理员可以在设备行点「复制原生 ADB 提示词」，自动填网关地址和端口。证书模式点「生成证书 AI 提示词」，得到锁定该设备的申请地址；执行机仍需本地证书文件。

若管理员开启[服务器直下载](hosted-cli.md)，设备页复制出的提示词会使用自托管 ZIP，不需要克隆仓库。校验完整 SHA-256 后解压，用 `python droidlatch-cli.pyz` 替代下面的 `python -m droidlatch`，其余参数相同。

## 1. 原生 ADB

```text
用原生 ADB 连接我的 DroidLatch 设备：
设备地址：<网关域名或 IP>:<设备端口>

运行 adb connect <设备地址>。
如果是首次连接且还未批准，告诉我去管理页审批。等我确认后，再运行同一条命令。
运行 adb -s <设备地址> get-state，显示 device 就表示连接成功。
```

ADB 自动使用执行机本地密钥，不用把公钥贴给 AI。管理员若需要，可在审批页核对访客指纹或公钥。

## 2. 客户端证书（mTLS），全程不用浏览器

下文用 `python` 代表运行 DroidLatch 的解释器。按实际环境换成 `python3`、`py -3` 或虚拟环境里的解释器路径即可，命令参数不变。

让管理员提供该手机的固定申请链接或一次性邀请链接。如果只有通用 `/join` 地址，再向管理员要设备 ID，并在提交命令加 `--device <设备ID>`。执行机需要本地客户端证书及匹配的私钥，连接时还需要服务端的公共 CA 文件。

```text
用客户端证书连接我的 DroidLatch 设备。用同一个 Python 3.11+ 解释器运行以下命令（从 DroidLatch 仓库根目录运行，或事先把包安装到该 Python 环境）：

1. 有申请链接但还没有回执文件时，执行一次：
python -m droidlatch cert-apply --join "<申请链接>" --name "<申请名称>" --cert "<客户端公有证书路径>"
2. 执行 python -m droidlatch cert-status 查询。若是 pending，告诉我去管理页审批，等我确认；不要重复申请。
3. 获批且 ready 为 true 后，在一个终端启动中继并保持运行：
python -m droidlatch cert-connect --cert "<客户端证书路径>" --key "<客户端私钥路径>" --ca "<服务器CA路径>"
4. 在同一台执行机的另一个终端运行 adb connect 127.0.0.1:15555，再用 adb -s 127.0.0.1:15555 get-state 确认显示 device。
```

- 默认将回执保存在本地 `droidlatch-receipt.json`，也可给三条命令统一传 `--receipt-file <路径>`。输出是 JSON 状态；不会打印回执或私钥。
- 如果管理页用 HTTP，给三条命令显式加 `--allow-http`。该选项仅影响申请和查询页面，不关闭证书中继的 TLS 校验。
- 提交时只读公有证书。私钥由连接命令在本地读取，不上传给审批接口，也不用粘贴到聊天。
- 已有获批的中继地址和授权编号时，也可跳过申请 CLI，使用 `python -m droidlatch relay-client --help` 查看手动连接参数。Bridge 的 APK 票据与访客证书无关。
