# DroidLatch

自托管的 Android ADB 访问网关。你在网页上审批访客；他们继续使用原生 adb 或 scrcpy。
授权长期有效，也可以一键让某人的现有连接断开并阻止重连。

## 能做什么

- 管理员登录、接受新申请开关、一次性邀请、待审批、长期授权、拒绝、踢出并撤销、操作记录。
- 每台手机各有独立 FRP STCP 通道。默认用固定端口的双向 TLS 校验访客证书，不改 SSH；兼容旧的 SSH 转发模式。
- 总开关立即断开全部连接，保留长期授权。关掉接收申请不影响已授权访客。
- Root 手机固定 ADB 端口、开机启动、FRP 和内部守护异常恢复、持久停用。平时不投屏；管理页显示实测 ADB 连通状态。
- 无 MCP 和大模型平台依赖；有需要可以在原生 ADB 之上另接现有 MCP。

## 连接路径

~~~text
访客本机 adb
  → 访客本机 DroidLatch 客户端（只监听回环）
  → VPS 固定端口（双向 TLS，核对证书和批准的授权）
  → DroidLatch 按授权分配的回环监听器（可主动断开）
  → VPS FRP STCP visitor（仅回环）
  → 手机 frpc（HTTPS/TLS 证书校验的 FRP 传输）
  → 手机固定端口 adbd（保留 ADB 密钥认证，禁止外部网卡访问）
~~~

管理页默认用私有 HTTP 或公网 HTTPS；也支持显式启用公网 HTTP。启用固定申请链接后，只有「接受新申请」打开时才收到自助申请，仍需管理员审批。网页不会执行任意 ADB、SSH 或 root 命令。访客必须是你信任的人：
原生 ADB 不是“只看屏幕”的权限，而且同一台手机不是多个独立桌面。

## 运行与发布

- [使用手册：人和 AI 怎么连接](docs/使用手册.md)
- [扩展：网页控制、原生 ADB、无 Root APK](docs/三种接入模式.md)
- [部署、验收和回滚](docs/deployment.md)
- [信任边界和撤销语义](docs/security.md)
- [实测记录](docs/verification.md)

本地不需要装 Python 第三方包。Python 3.11+：

~~~sh
python -m unittest discover -s tests -v
~~~

生产需要受维护的 Linux + systemd、Python 3.11+、FRP，以及已 Root 的 Android 测试手机；网页需要公开时再加 HTTPS 反代。
服务器必须由部署者控制。请结合目标 ROM 验证重启、换网、长待机和手机防火墙；FRP 在线不是手机一定可唤醒的保证。

授权文件、数据库、私钥、正式 FRP 配置、日志和手机截图均不进入仓库。MIT 许可。
