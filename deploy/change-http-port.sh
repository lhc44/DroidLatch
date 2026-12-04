#!/bin/sh
# Run on the DroidLatch VPS as root: sh DroidLatch-change-http-port.sh apply 8781
# Restore the previous web port: sh DroidLatch-change-http-port.sh rollback 8781
set -eu
umask 077
APP=/opt/droidlatch
PY=$APP/runtime/bin/python3
CONF=/etc/droidlatch/config.json
EDGE=$APP/http-edge
WEB=droidlatch-web.service
DIR=/etc/systemd/system/$WEB.d
OVERRIDE=$DIR/90-public-http-port.conf
ACTION=${1:-}
PORT=${2:-8781}
[ "$(id -u)" -eq 0 ] || { echo 'Run this on the VPS as root.' >&2; exit 1; }
case "$PORT" in ''|0*|*[!0-9]*) echo 'Invalid TCP port.' >&2; exit 64;; esac
[ "$PORT" -ge 1024 ] && [ "$PORT" -le 65535 ]
BACKUP=/root/droidlatch-http-port-$PORT

rollback() {
    [ -f "$BACKUP/active" ] || { echo 'No matching active port change.'; return 0; }
    if [ -f "$BACKUP/override.conf" ]; then
        cp -p "$BACKUP/override.conf" "$OVERRIDE"
    else
        rm -f "$OVERRIDE"
    fi
    install -m 0640 -o root -g droidlatch "$BACKUP/config.json" "$CONF.port-rollback"
    mv -f "$CONF.port-rollback" "$CONF"
    systemctl daemon-reload
    systemctl restart droidlatch.service "$WEB"
    rm -f "$BACKUP/active"
    echo 'Previous HTTP address restored. Phone, FRP files and approvals were not changed.'
}

case "$ACTION" in
  rollback) rollback; exit 0;;
  apply) ;;
  *) echo 'Usage: sh DroidLatch-change-http-port.sh apply|rollback [8781]' >&2; exit 64;;
esac

test -x "$PY"
test -x "$EDGE/caddy"
systemctl is-active --quiet droidlatch.service
systemctl is-active --quiet "$WEB"
test ! -e "$BACKUP"

target=$(ss -H -lnt)
if printf '%s\n' "$target" | awk -v port=":$PORT" '$4 ~ (port "$") {found=1} END {exit !found}'; then
    echo 'Requested TCP port is already occupied.' >&2
    exit 2
fi

candidate=$(mktemp /etc/droidlatch/config.port.XXXXXXXX)
changed=0
finish() {
    rc=$?
    if [ "$rc" -ne 0 ] && [ "$changed" -eq 1 ]; then rollback || :; fi
    rm -f "$candidate"
    exit "$rc"
}
trap finish EXIT

HOST=$("$PY" - "$CONF" "$candidate" "$PORT" <<'PYTHON'
import ipaddress
import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

source, target, port = sys.argv[1:]
port = int(port)
cfg = json.loads(Path(source).read_text(encoding='utf-8'))
old = urlsplit(cfg['public_origin'])
if old.scheme != 'http' or cfg.get('allow_insecure_public_http') is not True:
    raise SystemExit('Existing explicit public HTTP setup required')
ip = str(ipaddress.IPv4Address(old.hostname))
reserved = {5555, 5037, 7000, cfg['web_port'], cfg['tls_relay']['port']}
reserved.update(device['backend_port'] for device in cfg['devices'])
start, end = cfg['grant_ports']
if port in reserved or start <= port <= end:
    raise SystemExit('Requested port overlaps a DroidLatch service')
cfg['public_origin'] = f'http://{ip}:{port}'
Path(target).write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
print(ip)
PYTHON
)
chown root:droidlatch "$candidate"
chmod 0640 "$candidate"
cd "$APP"
runuser -u droidlatch -- "$PY" -m droidlatch check-config --config "$candidate"
DROIDLATCH_HTTP_HOST="$HOST:$PORT" "$EDGE/caddy" validate --config "$EDGE/Caddyfile" --adapter caddyfile

install -d -m 0700 "$BACKUP"
cp -p "$CONF" "$BACKUP/config.json"
if [ -f "$OVERRIDE" ]; then cp -p "$OVERRIDE" "$BACKUP/override.conf"; fi
install -d -m 0755 "$DIR"
touch "$BACKUP/active"
changed=1
printf '[Service]\nEnvironment=DROIDLATCH_HTTP_HOST=%s:%s\n' "$HOST" "$PORT" > "$OVERRIDE.next"
chmod 0644 "$OVERRIDE.next"
mv -f "$OVERRIDE.next" "$OVERRIDE"
mv -f "$candidate" "$CONF"
systemctl daemon-reload
systemctl restart droidlatch.service "$WEB"

"$PY" - "$HOST" "$PORT" <<'PYTHON'
import http.client
import json
import sys
import time

ip, port_text = sys.argv[1:]
port = int(port_text)

def get(path):
    with_client = http.client.HTTPConnection('127.0.0.1', port, timeout=2)
    try:
        with_client.request('GET', path, headers={'Host': f'{ip}:{port}'})
        resp = with_client.getresponse()
        return resp.status, resp.read()
    finally:
        with_client.close()

for attempt in range(8):
    try:
        status, body = get('/healthz')
        if status == 200 and json.loads(body)['ok']:
            break
    except OSError:
        pass
    time.sleep(1)
else:
    raise SystemExit('New HTTP endpoint is unhealthy')

for path, expected in [('/', 200), ('/join', 200), ('/live', 401)]:
    status, body = get(path)
    print(f'{path} HTTP {status}')
    if status != expected:
        raise SystemExit('Unexpected response on the new HTTP endpoint')

conn = http.client.HTTPConnection('127.0.0.1', port, timeout=2)
try:
    conn.request('POST', '/login', 'password=invalid-port-check-only', {
        'Host': f'{ip}:{port}', 'Origin': f'http://{ip}:{port}',
        'Content-Type': 'application/x-www-form-urlencoded',
    })
    resp = conn.getresponse()
    resp.read()
    # 401 confirms the new origin passed validation, but the dummy password did not.
    if resp.status != 401:
        raise SystemExit(f'New login origin check returned HTTP {resp.status}')
    print('POST /login HTTP 401 with exact new origin and deliberately invalid password')
finally:
    conn.close()
PYTHON
systemctl is-active droidlatch-web droidlatch droidlatch-frps droidlatch-visitor
ss -H -lnt | awk -v port=":$PORT" '$4 ~ (port "$") {print $4}'
printf 'New HTTP console: http://%s:%s/\nApplication: http://%s:%s/join\n' "$HOST" "$PORT" "$HOST" "$PORT"
