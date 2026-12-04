# 传统接入部署

这是 Root 手机、证书访客接入或兼容 SSH 模式的部署参考。从零布置新版公网 ADB，请先看[主要部署指南](self-hosting.md)。三个入口可以独立使用；不要把访客证书传输、Android 配对和网页登录混用。

## Root 手机与 FRP

1. 在受支持的 Linux VPS 安装 Python 3.11+、systemd 和官方 Linux FRP，手机侧准备 Android ARM64 FRP。验证下载包并检查端口冲突。
2. 执行 `sudo sh deploy/install-server.sh --tls` 安装代码和单元；它不启动服务、不修改 SSH。运行 `python3 -m droidlatch hash-password` 生成配置所需哈希。
3. 参照 [FRP 服务端](../deploy/frps.toml.example)、[VPS STCP visitor](../deploy/visitor.toml.example) 和[手机 frpc](../android/frpc.toml.example) 配置。两端使用相同隧道凭据，每台手机使用独立 STCP 名称和密钥。用受信 CA 验证 FRP 服务端，证书 SAN 对应真实域名，服务端私钥不放到手机。
4. 按 [Android 布局](../android/install-layout.txt) 安装手机脚本。保持 Android 密钥认证，只转发本机回环。先通过本机终端确认启停和防火墙，再启用可选开机钩子。确保保留 USB 或现场恢复路径。
5. 给每台设备分配独立的 VPS 回环 visitor 端口（示例首台 `15555`），在配置的 `devices` 注册，传统 ADB 使用 `legacy`。有多台手机时，FRP 上每个代理名、STCP 密钥和 visitor 端口必须独立。

```sh
sudo -u droidfrp /usr/local/bin/frps verify -c /etc/frp/frps.toml
sudo -u droidfrp /usr/local/bin/frpc verify -c /etc/frp/visitor.toml
cd /opt/droidlatch
sudo -u droidlatch python3 -m droidlatch check-config --config /etc/droidlatch/config.json
sudo systemctl enable --now droidlatch-frps droidlatch-visitor droidlatch
```

使用公网原生 ADB 或网页控制时，按[主要部署指南](self-hosting.md)安装可选依赖、配置独立 ADB server 和同一把网关 ADB key。在手机上核对并批准服务器的调试密钥。

## 证书访客模式

使用 [TLS relay 模板](../deploy/config.tls.example.json) 中的 `tls_relay`：证书必须匹配访客连接的主机名，访客得到公开 CA。访客向 `/join` 提交自己的客户端**公有证书**；经管理员批准后，凭回执页面给出的参数运行本地中继，再在本机使用 ADB 或 scrcpy。不要上传客户端私钥。没有邀请的申请是否受理，由设备固定申请链接与「接受新申请」控制。

## 旧版 SSH 转发（可选）

若已有该模式，使用 `sudo sh deploy/install-server.sh --ssh` 和 [SSH 模板](../deploy/sshd.conf.example)。应用使用独立、无 shell、仅公钥登录且只允许本地转发的账号；验证 `sshd -t` 和该账号的实际策略之后才重载。新部署走 [HTTP 主线](self-hosting.md)和受审批的原生 ADB，不需要更改 SSH；网页 HTTPS 可[按需开启](https.md)。

## 回滚

备份配置与设备数据库，并保留服务器 ADB/FRP 密钥。回滚时只恢复与本次更新对应的代码和配置；除非明确需要撤销其后的审批记录，不要覆盖生产数据库。检查 `/healthz`、监听端口、手机授权和逐台设备状态。
