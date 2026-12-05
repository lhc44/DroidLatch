# Root 手机长期挂机指南、常用命令与 AI 提示词

本文整理了 DroidLatch 装好后的**日常常用命令示例**、**Root 手机长期息屏挂机保活要点**，以及**可直接发给 AI 助手的参考提示词**，方便复用或协助他人快速上手。

> **安全提示**：以下所有地址、设备 ID、端口和密钥均为示例占位符，请勿将真实服务器 IP、口令、设备票据或私钥写入公开仓库或日志。

---

## 一、装好后的常用命令示例

### 1. 访客 / AI 端（原生公网 ADB）
```sh
# 首次连接会向管理员提交申请（此时不会接通手机）；管理员批准后再执行同一条命令
adb connect adb.example.net:17446

# 查看连接状态（返回 device 表示已连通）
adb -s adb.example.net:17446 get-state

# 常用调试与控制命令（多设备在线时务必带 -s）
adb -s adb.example.net:17446 shell getprop ro.product.model
adb -s adb.example.net:17446 shell dumpsys battery
adb -s adb.example.net:17446 shell input keyevent KEYCODE_WAKEUP   # 唤醒
adb -s adb.example.net:17446 shell input keyevent KEYCODE_SLEEP    # 息屏
adb -s adb.example.net:17446 install -r app.apk                    # 安装 APK
```

### 2. Root 手机本机维护（在手机 Root 终端执行）
```sh
# 查看 DroidLatch 守护、FRP、开机自启与内核保活锁状态
/system/bin/sh /data/adb/droidlatch/droidlatch-phone.sh status

# 启动 / 停止（stop 会写入停用标记，重启也不会自动拉起）
/system/bin/sh /data/adb/droidlatch/droidlatch-phone.sh start
/system/bin/sh /data/adb/droidlatch/droidlatch-phone.sh stop

# 开启 / 关闭开机自启（Magisk / KernelSU service.d）
/system/bin/sh /data/adb/droidlatch/droidlatch-phone.sh enable-boot
/system/bin/sh /data/adb/droidlatch/droidlatch-phone.sh disable-boot

# 开启 / 关闭内核保活锁（防止息屏进入深度休眠导致 frpc 心跳超时断联）
/system/bin/sh /data/adb/droidlatch/droidlatch-phone.sh enable-wakelock
/system/bin/sh /data/adb/droidlatch/droidlatch-phone.sh disable-wakelock

# 检查内核保活锁是否已持锁
grep -o droidlatch_frpc /sys/power/wake_lock
```

> 说明：新版 `droidlatch-phone.sh` 优先使用 `wadbd`，未安装时自动回退到原生 `setprop service.adb.tcp.port 5555` + 重启 `adbd`，无需额外安装 `wadbd`。

### 3. 服务端（VPS）常用运维命令
```sh
# 查看全部相关服务状态
systemctl status droidlatch.service droidlatch-web.service droidlatch-frps.service droidlatch-visitor.service droidlatch-adb-control.service --no-pager

# 健康检查
curl -fsS http://127.0.0.1:8782/healthz

# 查看网关与 FRP 最近日志
journalctl -u droidlatch.service -n 50 --no-pager
journalctl -u droidlatch-frps.service -n 50 --no-pager

# 查看服务端专用 ADB 中已连入的设备
ADB_VENDOR_KEYS=/var/lib/droidlatch/.android/adbkey /opt/droidlatch/phone-control-tools/adb -H 127.0.0.1 -P 15037 devices -l
```

---

## 二、网页控制与音视频功能速查

登录管理台进入「手机控制」并选定目标手机后，分为两个独立标签页（切换标签不断流）：

- **实时控制**：
  - 滑动开关按需开启静音 H.264 投屏，支持多档预设码率与 `0.01–0.60 Mbps` 自定义码率。
  - 支持边缘滑出不断触、全屏模式、「唤醒 / 息屏 / 返回 / 主页」快捷按键、文字剪贴板读写，以及「手机状态」按需弹窗（查看型号、电量、温度、亮屏/锁屏与活跃媒体流）。
  - 任何操作不自动补截图、失败不自动降级截图，仅手动点击「刷新截图」才请求截图。
- **摄像头与麦克风**：
  - **独立摄像头预览**（Android 12+）：默认关闭、恒定静音，支持前后镜头翻转、旋转 90°、水平镜像与独立码率；休眠冷启动 7 秒无首帧自动触发一次性唤醒重试。
  - **独立麦克风收音**（Android 11+）：默认关闭，仅采集手机现场麦克风（`audio_source=mic`），不混入系统媒体音频。
- **资源释放**：主动关开关、切换手机或关页立即释放 `scrcpy` 与端口转发；异常断网最长 24 秒自动回收，不录制、不落盘。

---

## 三、可直接复制给 AI 的提示词

### 1. 让 AI 通过公网原生 ADB 连接并操作手机
```text
你现在要通过 DroidLatch 网关连接一台已授权的 Android 手机。
连接地址：<你的网关域名或IP>:<设备公网ADB端口>

请按以下规则执行：
1. 先运行 `adb connect <地址>`。如果首次连接未进入 `device` 状态，说明申请已提交，停下来提示我到管理台点击批准，不要反复死循环重试。
2. 批准后再次运行 `adb connect <地址>`，并用 `adb -s <地址> get-state` 确认返回 `device`。
3. 后续所有 adb 命令都必须显式带上 `-s <地址>`，不要影响本机其他设备。
4. 先向我汇报手机型号、Android 版本和当前电量，再按我的指令执行后续操作。
```

### 2. 让 AI 协助部署一台新的 Root 手机接入 DroidLatch
```text
请帮我把一台新的 Root Android 手机接入现有的 DroidLatch 网关（仓库：lhc44/DroidLatch）。
架构要求：
1. 手机端采用 Root 传统 ADB（固定本地 5555 端口 + iptables 拦截非回环访问）+ 私有 FRP STCP 隧道，保留 ADB 密钥认证（ro.adb.secure=1）。
2. 参考仓库中的 `android/install-layout.txt`、`android/droidlatch-phone.sh`、`android/service.d-droidlatch.sh` 和 `android/frpc.toml.example` 准备手机端文件。
3. 在服务器侧为新手机分配一个不冲突的回环端口与独立 STCP secretKey，更新 `visitor.toml` 与 `/etc/droidlatch/config.json` 后重启对应服务。
4. 手机端执行 `enable-boot` 和 `enable-wakelock` 启用开机自启与内核防休眠锁，重启验证自动回连。
5. 注意：不要把任何真实口令、私钥、token 或公网 IP 写入代码、日志或文档。
```

### 3. 让 AI 协助给 DroidLatch 做二次开发或排障
```text
请先阅读仓库根目录的 `README.md` 以及核心文件：`droidlatch/scrcpy.py`、`droidlatch/screen_mp4.py`、`droidlatch/control.py`、`droidlatch/web.py`、`droidlatch/assets/control.js`。
核心约束：
1. 保持项目以「ADB 透传与设备审批网关」为主，网页控制、摄像头预览、麦克风收音均保持按需开启、默认关闭、三路租约独立、不录制不落盘。
2. 不要后台轮询手机亮屏状态，不要自动补截图，不要把管理员口令、设备票据或私钥写入代码或日志。
3. 改动前后先跑本地 `python -m unittest discover -s tests -p "test_*.py"` 验证无回归，线上部署前先备份当前版本再重启验证 `/healthz`。
```
