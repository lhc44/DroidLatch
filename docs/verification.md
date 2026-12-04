# 验证与测试

```sh
python -m pip install -e '.[public-adb]'
python -m unittest discover -s tests -v
node --check droidlatch/assets/ui.js
node --check droidlatch/assets/control.js
```

测试覆盖配置验证、SQLite 审批持久化、HTTP 认证和 CSRF、按设备开放、取回票据时不轮换、TLS 转发及撤销。公网原生 ADB 测试验证未获批请求不会转发到后端，撤销后原连接断开，同一密钥需要新申请和新审批。Linux 环境下另有真实 OpenSSH 隔离测试和 Android 脚本的进程级测试。部分测试需要 OpenSSL、官方 ADB 或 Linux；依赖不可用时会跳过，不能视为真机验证。

部署验收：用自己的两台电脑和一台自有测试手机验证首连申请、批准、拒绝、踢出并重新审批；另测手机息屏、换网和重启后的行为。不要在真实部署中运行会重置全局状态或修改设备配置的测试。
