# 可选：只给管理网页加 HTTPS

先按 [HTTP 部署指南](self-hosting.md)完成安装。此文只切换浏览器到网关的这一段，不改变 Android 配对、FRP、原生 ADB、证书中继、设备数据或已批准的密钥。

1. 备份应用 JSON、Caddyfile 和 `droidlatch` 的 systemd 覆盖配置。准备客户端信任的证书。若由 Caddy 自动签发，先将域名指向服务器，并按签发方式开放所需入口。
2. 用 [HTTPS Caddy 模板](../deploy/Caddyfile.example)替换 HTTP 站点块，保留反代目标 `127.0.0.1:8780` 和客户端地址头覆盖。收回旧的公开 HTTP 管理监听（例如 `8781`），不让两个入口同时承载登录。
3. 将 `public_origin` 设为实际的 `https://主机[:端口]`，将 `allow_insecure_public_http` 和 `phone_control.allow_public_http` 设为 `false`，保留 `insecure_local: false`。`phone_control.private_web_port` 可以保留作为回环运维入口。移除 systemd 覆盖中的 `DROIDLATCH_DEV_HTTP_ADMIN`、`DROIDLATCH_DEV_HTTP_PAIR`，保留现用的 `ExecStart`。
4. 使用主指南的 `check-config` 和 `caddy validate` 验证，再重载 Caddy 和 systemd 配置，重启 `droidlatch`。切换会中断当前连接；在维护窗口操作。
5. 确认从 HTTPS 重新登录、刷新控制页，并检查证书申请链接使用新地址。重新复制先前指向 HTTP 的申请链接或 AI 提示词。证书 CLI 不再需要 `--allow-http`；原生 ADB 地址、设备端口和授权不变。

切换失败时恢复备份的应用配置、systemd 覆盖和 Caddyfile，重新验证后重载。示例 Caddyfile 带 HSTS；如果计划试用后可能退回同一主机的 HTTP，试用期间先省略 HSTS，否则已经缓存该策略的浏览器可能继续强制 HTTPS。
