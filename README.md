# DroidLatch

DroidLatch 是面向自有或获授权 Android 设备的自托管远程调试网关。设备所有者在网页中管理手机、审批访客和撤销访问；访客获批后可用官方 ADB 或 scrcpy 连接，不需要管理员账号。

## 快速开始

1. 按[部署指南](docs/self-hosting.md)在 Linux 服务器上启动网关和 HTTPS 管理台。
2. 按[设备接入](docs/三种接入模式.md)接入手机：无 Root 用 Bridge 和 Android 无线调试，Root 可用私有 FRP 隧道。
3. 在管理台为目标手机开启公网 ADB 和新申请，把设备行生成的连接命令发给访客。
4. 访客第一次连接只提交申请。管理员批准后，访客重跑同一条命令即可接入。

## 文档

| 你想做什么 | 从这里开始 |
| --- | --- |
| 配对、审批、撤销、排查连接问题 | [使用手册](docs/使用手册.md) |
| 接入 AI 执行器，无浏览器提交证书申请 | [AI 接入与提示词](docs/ai-integration.md) |
| 本地开发、运行测试、提交改动 | [贡献指南](CONTRIBUTING.md) |
| 了解权限、信任关系，或报告漏洞 | [安全模型](docs/security.md) · [漏洞报告](SECURITY.md) |

## 技术栈

| 模块 | 技术 |
| --- | --- |
| 网关与控制台 | Python 3.11+、SQLite、服务端生成 HTML、原生 JavaScript |
| 部署与传输 | Linux / systemd、Caddy（示例）、FRP STCP/TLS、pyOpenSSL |
| Android | Java 前台服务（ARM64 Bridge）；Root 模式可用 Shell 脚本 |
| 访客 | Android Platform-Tools，支持 ADB 与 scrcpy |

手机调试授权和访客审批彼此独立。不要把手机原始 ADB 端口直接映射到公网。

## 许可证

[MIT](LICENSE)。
