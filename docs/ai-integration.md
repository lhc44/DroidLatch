# AI 接入：两套可复制的连接提示词

让 AI 在能执行命令的环境中运行。原生 ADB 模式需要 Android Platform-Tools；证书模式还需要 Python 3.11+ 和 DroidLatch 客户端代码。把占位符换成实际值即可。

## 1. 原生 ADB

```text
用原生 ADB 连接我的 DroidLatch 设备：
设备地址：<网关域名或 IP>:<设备端口>

运行 adb connect <设备地址>。
如果是第一次连接且还未批准，告诉我去管理页审批，等我确认后再运行同一条命令。
运行 adb -s <设备地址> get-state，显示 device 就表示连接成功。
```

不需要把 ADB 公钥贴给 AI。执行端的 ADB 自动使用本机密钥，管理员可在审批页核对访客指纹或公钥。

## 2. 客户端证书（mTLS）

```text
用客户端证书连接我的 DroidLatch 设备。
从 DroidLatch 项目目录启动本地中继，并保持它运行：

python -m droidlatch relay-client --host <网关域名或IP> --port <证书中继端口> --grant <已批准的授权编号> --local-port <本地端口> --cert "<客户端证书路径>" --key "<客户端私钥路径>" --ca "<服务器CA路径>"

在同一台机器运行：
adb connect 127.0.0.1:<本地端口>
adb -s 127.0.0.1:<本地端口> get-state

显示 device 就表示连接成功；如果失败，报告报错。
```

申请网页接收的是访客的**公有客户端证书**（PEM），不是 ADB 公钥，也不是私钥。批准后可以从回执页复制连接参数；AI 只需要能访问本地证书文件的路径，不需要在对话中粘贴任何私钥内容。Bridge 的「APK 票据」是另一种设备接入配置，不用于访客连接。
