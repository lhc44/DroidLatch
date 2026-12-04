# 贡献指南

## 本地开发

需要 Git 和 Python 3.11 或更高版本。先检出源码，两组命令任选一组，在仓库根目录运行。命令会创建仓库专用的 `.venv`，直接调用里面的 Python，不需要激活环境，也不需要修改 PowerShell 执行策略。

```sh
git clone https://github.com/lhc44/DroidLatch.git
cd DroidLatch
```

### macOS / Linux

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[public-adb]'
.venv/bin/python -m unittest discover -s tests -v
```

### Windows PowerShell

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e '.[public-adb]'
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

如果没有 `py` 启动器，用已加入 PATH 的 Python 3.11+（例如 `python`）创建环境。如果已有虚拟环境，可将创建步骤省略，并把后续命令里的解释器换成你自己的。这里的命令只用于开发和单元测试；部署服务看[部署指南](docs/self-hosting.md)，构建手机 APK 看[设备接入](docs/三种接入模式.md#构建-bridge-apk)。

## 提交改动

- 优先提交可复现的小改动；涉及行为变化时同步更新测试和对应指南。
- 报告问题时写明平台、Android / ADB / FRP 版本、复现步骤，以及去除凭据后的错误日志。
- 安全问题按[漏洞报告说明](SECURITY.md)私下报告，不要在公开 Issue 贴密钥、票据或配对码。
