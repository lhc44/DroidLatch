# DroidLatch

DroidLatch 是一个自托管 Android 远程访问网关。设备所有者在网页添加设备、审批访客和撤销授权。获批访客可使用官方 ADB 或 scrcpy，不需要管理员口令。适合自有测试机、远程调试和授权设备管理。

## 快速开始

1. 按[从零部署](docs/self-hosting.md)配置 Linux 服务器、HTTPS、FRP 和 ADB 网关。
2. 按[设备接入](docs/三种接入模式.md)选择 Root 或无 Root。无 Root 使用 Bridge 和 Android 11+ 的无线调试，Root 可走受限的传统 ADB 与私有 FRP 隧道。
3. 在设备管理中选择要开放的手机，点击「开启公网 ADB」。新设备默认关闭；开启后会分配固定端口。
4. 打开「接受新申请」，把该设备的连接命令发给访客。访客第一次连接只提交申请，不会接通手机；管理员批准后，对方再运行同一条命令。
5. [使用手册](docs/使用手册.md)介绍复制票据、配对、审核、撤销和排障；[AI 接入指南与提示词](docs/ai-integration.md)介绍如何接入你的执行器。

## 架构与技术栈

```text
管理员浏览器 ── HTTPS ── Caddy ── DroidLatch + SQLite
访客 ADB ── TLS + 设备级授权 ── DroidLatch ── FRP STCP/TLS ── Android
```

| 模块 | 技术 |
| --- | --- |
| 控制面 | Python 3.11+、标准库 HTTP 服务、SQLite、systemd |
| 网页 | 服务端生成 HTML，CSS 和原生 JavaScript，无前端构建步骤 |
| 传输 | FRP STCP/TLS；公网原生 ADB 使用 pyOpenSSL 和 cryptography |
| 手机 | Android Java 前台服务（ARM64 Bridge）；Root 模式使用 Shell 和可选开机钩子 |
| 客户端 | Android Platform-Tools、可选 scrcpy 或 ADB MCP 适配器 |

### 权限边界

- 手机与服务器的 Android 配对不等于访客授权。无 Root 设备的 6 位码只用于机主给网关配对。
- 「踢出并撤销」立即断开旧连接并撤销旧批准；同一密钥重连时最多提交一条新的待审批申请，不自动恢复访问。
- 网页可按需截图、点击和滑动；原生 ADB 的权限比网页控制更宽。只批准可信电脑，不对公网映射 Android 的原始调试端口或 ADB server。
- 关闭单台设备公网入口不影响其他设备；关闭远程总开关会断开数据连接但保留已有审批记录。

## 开发与贡献

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[public-adb]'
python -m unittest discover -s tests -v
```

Windows 激活命令：` .\.venv\Scripts\Activate.ps1 `。提交前请同时检查相关 Shell 和 JavaScript。报告问题时附系统、Android/ADB/FRP 版本、复现步骤和去除密钥后的错误信息；安全问题见 [SECURITY.md](SECURITY.md)。

[部署](docs/self-hosting.md) · [使用](docs/使用手册.md) · [设备接入](docs/三种接入模式.md) · [AI 接入](docs/ai-integration.md) · [安全模型](docs/security.md) · [MIT 许可](LICENSE)
