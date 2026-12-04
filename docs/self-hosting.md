# 从零部署 DroidLatch

本例使用公网 HTTPS 管理页、逐设备审批的原生 ADB，以及一台无 Root 手机。Root 设备参照[传统接入部署](deployment.md)和[设备接入](三种接入模式.md)。例子中的 `latch.example.net` 必须换成自己的域名。

## 1. 准备服务器与入口

- 受支持的 Linux、systemd、Python 3.11+（含 venv）、Caddy 或等效 HTTPS 反向代理、官方 Platform-Tools、Linux 版 FRP。
- 把域名指向服务器。允许 HTTPS 所需端口、受保护的 FRP 服务端口以及为公网 ADB 预留的 TCP 端口；示例采用四个 FRP 槽位 `20100–20103`、公网 ADB 池 `17446–17453`。建议限制入口来源。
- `8780`（应用 HTTP）、`15037`（ADB server）、`15800–15807`（FRP visitor 与配对 visitor）只在回环使用。不要开放系统的 `5037`、`5555`，也不要直接映射 Android 动态调试端口。

## 2. 安装与生成配置

在服务器检出仓库。将已校验的 Linux FRP 二进制及官方 `adb` 安装到示例指定路径，检查它们可运行。在部署目录执行：

```sh
sudo sh deploy/install-server.sh --tls
sudo install -m 0640 -o root -g droidlatch \
  deploy/config.public-adb.example.json /etc/droidlatch/config.json
sudo python3 -m venv /opt/droidlatch/venv
sudo /opt/droidlatch/venv/bin/python -m pip install 'pyOpenSSL>=25.3,<26'
sudo /opt/droidlatch/venv/bin/python -m droidlatch hash-password
```

示例覆盖命令仅用于首次部署。已有安装先备份自己的配置和数据库，不要用模板覆盖。填入生成的密码哈希、自己的域名和私有路径。配置与服务端密钥保持 `root:droidlatch`、`0640`，不将真实值提交到仓库。

- **浏览器 HTTPS**：设置 `public_origin` 为反代的实际 HTTPS 地址。用 [Caddy 示例](../deploy/Caddyfile.example)，替换域名。若不用 Caddy，反代必须覆盖 `X-DroidLatch-Client` 为可信边缘取得的连接来源，而不是透传用户提供的值。
- **FRP TLS**：将与你域名匹配的服务器证书、私钥和公共 CA 文件放到配置指定的位置。可以使用自己的 CA 签发带域名 SAN 的服务器证书，或选用受信任的签发链。手机只经 Bridge 票据得到公共 CA，不接触服务器私钥或 CA 私钥。
- **网关 ADB 身份**：创建目录并生成网关专用密钥。让 `public_adb.adb_key` 和 `phone_control.adb_key` 指向同一把密钥，否则网页配对成功不代表公网网关能够连接后端。

```sh
sudo install -d -m 0700 -o droidlatch -g droidlatch /var/lib/droidlatch/adb
sudo -u droidlatch sh -c 'umask 077; /usr/local/bin/adb keygen /var/lib/droidlatch/adb/key'
```

`deploy/install-server.sh` 不会自行安装第三方依赖，也不会启动服务。为启用公网 ADB，使用 `sudo systemctl edit droidlatch` 配置服务使用刚创建的 venv：

```ini
[Service]
ExecStart=
ExecStart=/opt/droidlatch/venv/bin/python -m droidlatch serve --config /etc/droidlatch/config.json
```

示例的 `managed_devices` 由 DroidLatch 自己管理 FRP 实例，不需要启动 Root 模式的独立 FRP 单元。需要静态 Root 设备时，在 `devices` 注册对应回环后端并单独配置 FRP。既有固定公网端口可保存在 `public_adb.ports`；动态端口池用 `public_adb.device_ports`，不与固定端口或其他服务端口重叠。

## 3. 检查并启动

```sh
cd /opt/droidlatch
sudo -u droidlatch /opt/droidlatch/venv/bin/python -m droidlatch check-config --config /etc/droidlatch/config.json
sudo systemctl daemon-reload
sudo systemctl enable --now droidlatch-adb-control droidlatch
sudo systemctl is-active droidlatch-adb-control droidlatch
curl --fail http://127.0.0.1:8780/healthz
```

验证反代配置并启动自己的 HTTPS 站点。登录后，按[使用手册](使用手册.md)添加手机、绑定 Bridge、首次配对，确认网页截图后再逐台开启公网 ADB。

## 4. 验收、更新和恢复

- 从一台未获批的电脑连接，确认只进入待审批；批准后才可用 `adb -s 主机:端口 get-state` 验证。
- 踢出并撤销、同一身份重连，确认只出现新申请且必须重新批准。再测关闭「接受新申请」或只关闭一台设备的公网入口。
- 更新前备份配置、数据库及密钥，以及数据库同目录的 `managed-phones/`。保留网关 ADB 密钥，否则手机会要求重新配对。备份应限制权限并按需要加密。
- 让服务器和手机分别测试重启、换网、息屏和恢复。端口可达不等于设备已授权；Android 无线调试与系统后台限制因 ROM 而异。
