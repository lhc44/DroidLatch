# 从自己的服务器分发证书 CLI

这是可选功能。访客不需要 Git、源码或 pip，只需要 Python 3.11+ 以及官方 Android Platform-Tools。设备审批、证书校验和原生 ADB 不变。

## 管理员

1. 在源码根目录构建。指定用于验证证书中继的**公共 CA**（请勿使用私钥、客户端密钥、设备票据或回执）：

```sh
python3 -m droidlatch.cli_bundle --ca /path/to/public-relay-ca.crt --out droidlatch-cli.zip
```

2. 安装到服务可读、普通用户不可写的位置，例如：

```sh
sudo install -o root -g droidlatch -m 0640 droidlatch-cli.zip /etc/droidlatch/visitor-cli.zip
sudo systemctl edit droidlatch
```

在服务覆盖配置中加入，不要覆盖已有的启动和 HTTP 设置：

```ini
[Service]
Environment=DROIDLATCH_CLI_BUNDLE=/etc/droidlatch/visitor-cli.zip
```

保存后执行 `sudo systemctl daemon-reload` 和 `sudo systemctl restart droidlatch`。回滚时移除该环境变量并重新启动。发布包由公开下载路由提供，不需要给访客管理员权限。链接包含包的 SHA-256 前缀；更换包后请重新复制提示词。

3. 登录网页，到对应设备那一行点「生成证书 AI 提示词」。提示词包含下载命令、完整 SHA-256、申请链接和连接步骤。网页使用 HTTP 时，从可信消息单独发给访客构建时打印的完整 SHA-256，不要只相信同一 HTTP 页面返回的校验值。

## 访客

下载后核对完整 SHA-256；不一致不要解压或运行。包内有 `droidlatch-cli.pyz` 和 `server-ca.crt`。有现成回执就沿用原来的证书和私钥；新访客用管理页提供的设备申请链接提交公有证书，等待批准。连接流程见 [AI 接入](ai-integration.md)。管理网页用 HTTP 不代表中继也用 HTTP，不要禁用中继 TLS 校验。
