# DroidLatch

DroidLatch 是面向自有或获授权 Android 设备的自托管远程调试与实时控制网关。设备所有者在浏览器中即可完成手机实时投屏操控、独立摄像头预览、独立现场麦克风收音、设备管理、访客审批与撤销；访客获批后可用官方 ADB 或 scrcpy 连接，不需要管理员账号。

## 核心功能

- **网页实时投屏与触控（scrcpy 4.0 + 纯 Python fMP4）**
  - 基于 `scrcpy 4.0` 与服务端纯 Python H.264 → fMP4 封装，浏览器直接通过 MSE 低延迟播放，支持点击、滑动（含边缘滑出不断触）、文字剪贴板读写，以及「唤醒 / 返回 / 主页」快捷操作与全屏模式。
  - 支持多档预设码率（`0.6 / 1.2 / 2.4 Mbps`）及 `0.01–0.60 Mbps` 自定义超低码率；静止画面与短暂切后台不会误判为断流。
- **独立摄像头预览（Android 12+）**
  - 与投屏、麦克风完全隔离，默认关闭、按需开启；仅传输画面（静音、不收音），支持后置 / 前置镜头翻转与独立码率控制（默认 `0.30 Mbps`，支持 `0.15–2.40 Mbps` 及自定义码率）。
  - 切镜头或切码率不影响正在运行的投屏或麦克风会话；遇到手机深度休眠冷启动失败时，自动触发一次性唤醒重试（不轮询亮屏状态）。
- **独立麦克风收音（Android 11+）**
  - 仅采集手机现场麦克风（`audio_source=mic`），不混入系统媒体音频、不启动摄像头；服务端纯 Python AAC-LC → fMP4 封装，浏览器原生播放，无需 FFmpeg 转码。
- **按需启动与自动资源释放**
  - 三路媒体（投屏、摄像头、麦克风）各自独立租约，不录制、不落盘。
  - 主动关闭开关、切换设备或关页时立即终止对应 `scrcpy` 进程、移除 `adb forward` 并清理手机端临时文件；网络异常断开时由 `24s` 租约超时自动兜底回收。
- **双端响应式控制台**
  - 电脑端与手机端自适应布局，采用中性灰蓝界面与高对比度翠绿在线状态指示，接入控制与三路媒体均采用滑动开关；控制页分为「实时控制」与「摄像头与麦克风」双标签页，切换标签不断流。
- **设备接入与访客审批**
  - 支持无 Root Android 11+ ARM64 手机（Bridge APK + 无线调试）与 Root 手机（传统 ADB + 私有 FRP 隧道）。
  - 首次连入只提交申请，管理员审批后才放行；支持随时拒绝、撤销并断开连接，或暂停单台设备访问。
  - 支持原生 ADB 与客户端证书 CLI 两种 AI 执行器接入方式。

## 快速开始

1. 按 [HTTP 部署指南](docs/self-hosting.md) 在 Linux 服务器上启动网关与网页控制台（支持纯 HTTP 直访；如需加密浏览器入口，可按 [可选 HTTPS](docs/https.md) 单独启用）。
2. 在服务器放置校验通过的 `scrcpy-server` 组件并配置 `DROIDLATCH_SCRCPY_SERVER` 环境变量，即可启用网页实时画面、摄像头预览与麦克风收音。
3. 按 [设备接入](docs/三种接入模式.md) 将手机接入网关：无 Root 用 Bridge 和 Android 无线调试，Root 可用私有 FRP 隧道。
4. 登录控制台进入「手机控制」即可使用实时投屏、摄像头预览和麦克风收音；如需开放给访客，开启公网 ADB 和新申请并将连接命令发给访客即可。

## 文档索引

| 你想做什么 | 从这里开始 |
| --- | --- |
| 服务器部署与 HTTP 配置 | [HTTP 部署指南](docs/self-hosting.md) · [可选 HTTPS](docs/https.md) |
| 设备接入、配对与管理 | [三种接入模式](docs/三种接入模式.md) · [设备管理](docs/设备管理.md) · [使用手册](docs/使用手册.md) |
| 公网原生 ADB 与 AI 接入 | [公网原生 ADB](docs/公网原生ADB.md) · [AI 接入与提示词](docs/ai-integration.md) · [服务器直下载 CLI](docs/hosted-cli.md) |
| Root 长期挂机、常用命令与 AI 提示词 | [Root 长期挂机指南与命令示例](docs/root-long-term-guide.md) |
| 本地开发、运行测试、提交改动 | [贡献指南](CONTRIBUTING.md) |
| 了解安全边界或报告漏洞 | [安全模型](docs/security.md) · [漏洞报告](SECURITY.md) |

## 技术栈

| 模块 | 技术 |
| --- | --- |
| 网关与控制台 | Python 3.11+、SQLite、服务端生成 HTML、原生 JavaScript / CSS |
| 实时媒体链路 | scrcpy 4.0（H.264 视频 / AAC-LC 音频）、纯 Python fMP4 封装、浏览器 MSE + EventSource 保活 |
| 部署与传输 | Linux / systemd、Caddy、FRP STCP/TLS、pyOpenSSL |
| Android | Java 前台服务（ARM64 Bridge）；Root 模式可用 Shell 脚本 |
| 访客客户端 | Android Platform-Tools，支持官方 ADB 与 scrcpy |

## 安全提示

- HTTP 仅指浏览器到管理台的访问段，不影响底层 ADB/FRP 隧道的 TLS 加密；在不可信公网使用管理台时建议启用 HTTPS。
- 不要将手机原始 ADB 端口直接映射到公网，也不要将管理员口令、设备票据、私钥或真实服务器地址写入代码或公开仓库。

## 许可证

[MIT](LICENSE)。
