# 从零部署：HTTP 管理页与公网 ADB

按这篇部署，可直接用 HTTP 网页登录、审批、控制手机和输入无线调试配对码；访客用官方 ADB 接入。HTTP 只用于网页，FRP、原生公网 ADB 和证书中继仍各自使用 TLS。网页 HTTPS 可以以后再加，见[可选 HTTPS](https.md)。Root 设备另见[传统接入部署](deployment.md)。

示例地址是 `http://latch.example.net:8781`，不是项目公共服务。换成自己的域名或固定 IPv4；HTTP 网页本身不需要域名证书。明文 HTTP 无法保护口令、会话、票据和配对码，不要在不可信网络传这些值。建议限制管理入口的来源，或使用 VPN；对不可信网络开放管理页时，使用 HTTPS。

## 1. 准备服务器与入口

- 受支持的 Linux、systemd、Python 3.11+（含 venv）、Caddy（HTTP 反向代理）、OpenSSL、[官方 Android Platform-Tools](https://developer.android.com/tools/releases/platform-tools)、[FRP](https://github.com/fatedier/frp/releases/tag/v0.72.0)（建议和 Bridge 使用同一版本）。
- 在服务器安装解压后的 `adb`、`frps` 和 `frpc` 到 `/usr/local/bin/`；按服务器 CPU 架构下载对应的官方发行包。
- 防火墙和云安全组只放行所需 TCP 入口：`8781`（HTTP 网页）、`20100–20103`（手机 FRP 槽位）、`17446–17453`（原生 ADB 端口池）。如果证书访客需要从外部接入，再放行 `7443`。
- `8780`（应用 HTTP）、`8782`（保留的回环管理口，无需用它登录公网页面）、`15037`（ADB server）、`15800–15807`（FRP visitor 与配对 visitor）只在回环使用。不要开放系统的 `5037`、`5555`，也不要直接映射 Android 动态调试端口。

## 2. 安装与生成配置

在服务器上用 Git 检出 [DroidLatch 源码](https://github.com/lhc44/DroidLatch)，然后进入仓库根目录。安装命令中的 `--tls` 指免 SSH 的数据传输方案，不会打开网页 HTTPS：

```sh
sudo sh deploy/install-server.sh --tls
sudo install -m 0640 -o root -g droidlatch \
  deploy/config.public-adb.http.example.json /etc/droidlatch/config.json
sudo python3 -m venv /opt/droidlatch/venv
sudo /opt/droidlatch/venv/bin/python -m pip install 'pyOpenSSL>=25.3,<26'
(cd /opt/droidlatch && sudo /opt/droidlatch/venv/bin/python -m droidlatch hash-password)
```

示例覆盖命令仅用于首次部署。已有安装先备份自己的配置和数据库，不要用模板覆盖。将生成的哈希填入 `admin_password_hash`，并替换示例域名及本机路径。配置与服务端密钥保持 `root:droidlatch`、`0640`，不将真实值提交到仓库。

- **对外地址**：把 JSON 中的示例域名换成自己的地址，含 `public_origin`、`managed_devices.host`、`public_adb.host`、`tls_relay.host` 和 `ssh_host`。如果改了 HTTP 端口，反代监听端口也要改。保留 `allow_insecure_public_http: true`、`phone_control.allow_public_http: true` 和 `phone_control.private_web_port: 8782`；最后一项仍须配置，但不应映射到公网。
- **HTTP 反代**：把 [HTTP Caddy 模板](../deploy/Caddyfile.public-http.example)的站点块加入 Caddyfile，把主机和端口改成实际值。保留站点地址前的 `http://`，避免 Caddy 自动启用 HTTPS。反代必须保留原始 Host，并把 `X-DroidLatch-Client` 覆盖成代理看到的客户端地址，不透传访客提交的同名头。
- **传输证书**：按照下例为数据传输生成证书，或使用等效证书。手机 Bridge 只从票据得到公开 CA，服务器私钥和 CA 私钥不分发。
- **网关 ADB 身份**：创建目录并生成网关专用密钥。让 `public_adb.adb_key` 和 `phone_control.adb_key` 指向同一把密钥，否则网页配对成功不代表公网网关能够连接后端。

如已有有效证书，跳过此段，避免覆盖旧证书导致设备掉线。下面指令在一个新的私有工作目录生成传输证书；若使用 IP，令 `host` 为实际 IP，并把 `san` 改成 `IP:$host`。

```sh
umask 077
work=$(mktemp -d)
cd "$work"
host=latch.example.net
san="DNS:$host"

openssl req -x509 -newkey rsa:3072 -nodes -sha256 -days 3650 \
  -subj '/CN=DroidLatch Transport CA' \
  -addext 'basicConstraints=critical,CA:TRUE' \
  -addext 'keyUsage=critical,keyCertSign,cRLSign' \
  -keyout ca.key -out ca.crt
openssl req -new -newkey rsa:2048 -nodes -sha256 \
  -subj "/CN=$host" -keyout server.key -out server.csr
printf 'subjectAltName=%s\nextendedKeyUsage=serverAuth\n' "$san" > server.ext
openssl x509 -req -in server.csr -CA ca.crt -CAkey ca.key -CAcreateserial \
  -days 365 -sha256 -extfile server.ext -out server.crt

sudo install -m 0640 -o root -g droidlatch server.crt /etc/droidlatch/frp.crt
sudo install -m 0640 -o root -g droidlatch server.key /etc/droidlatch/frp.key
sudo install -m 0640 -o root -g droidlatch ca.crt /etc/droidlatch/frp-ca.crt
```

将工作目录里的 CA 私钥另行离线保管，以便续签；不要把它部署到服务目录或提交到 Git。以下 ADB 密钥同样只在首次安装时生成。

```sh
sudo install -d -m 0700 -o droidlatch -g droidlatch /var/lib/droidlatch/adb
sudo -u droidlatch sh -c 'umask 077; /usr/local/bin/adb keygen /var/lib/droidlatch/adb/key'
```

`deploy/install-server.sh` 不会自行安装第三方依赖，也不会启动服务。为启用公网 ADB，使用 `sudo systemctl edit droidlatch` 配置服务使用刚创建的 venv，并显式开启公网 HTTP 管理和网页配对：

```ini
[Service]
ExecStart=
ExecStart=/opt/droidlatch/venv/bin/python -m droidlatch serve --config /etc/droidlatch/config.json
Environment=DROIDLATCH_DEV_HTTP_ADMIN=1
Environment=DROIDLATCH_DEV_HTTP_PAIR=1
```

不设置第一个环境变量时，公网 HTTP 不能审批或修改配置；不设置第二个变量时，公网网页没有无线配对入口。开启后仍需要登录和请求校验，不会自动批准访客。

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

验证并重载 Caddy；如果不是 systemd 安装，用你的反代服务管理方式重载：

```sh
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl reload caddy
curl --fail http://latch.example.net:8781/healthz
```

浏览器打开 `http://latch.example.net:8781/`，用生成哈希时设置的管理员密码登录。按[使用手册](使用手册.md)添加手机、导入 Bridge 票据，并在手机显示配对码时在网页完成首次配对。先确认能截图，再开启该手机的公网 ADB。

## 4. 验收、更新和恢复

- 从一台未获批的电脑连接，确认只进入待审批；批准后才可用 `adb -s 主机:端口 get-state` 验证。
- 踢出并撤销、同一身份重连，确认只出现新申请且必须重新批准。再测关闭「接受新申请」或只关闭一台设备的公网入口。
- 更新前备份配置、数据库及密钥，以及数据库同目录的 `managed-phones/`。保留网关 ADB 密钥，否则手机会要求重新配对。备份应限制权限并按需要加密。
- 让服务器和手机分别测试重启、换网、息屏和恢复。端口可达不等于设备已授权；Android 无线调试与系统后台限制因 ROM 而异。
