#!/bin/sh
# Isolated HTTPS edge for DroidLatch phone control. Does not edit the HTTP edge.
set -eu
umask 077
CADDY=/opt/droidlatch/http-edge/caddy
PY=/opt/droidlatch/runtime/bin/python3
CONF=/etc/droidlatch/control-edge.Caddyfile
UNIT=/etc/systemd/system/droidlatch-control-edge.service
NAME=droidlatch-control-edge.service
test "$(id -u)" -eq 0

if test "${1:-}" = --rollback; then
    test -f "$UNIT" && grep -q '^Description=DroidLatch independent HTTPS control edge$' "$UNIT"
    systemctl disable --now "$NAME"
    rm -f "$UNIT" "$CONF"
    systemctl daemon-reload
    echo HTTPS_CONTROL_EDGE_REMOVED
    exit
fi

input=${1:?public IPv4 required}
HOST=$("$PY" -c 'from ipaddress import IPv4Address; import sys; x=IPv4Address(sys.argv[1]); assert x.is_global; print(x)' "$input")
PUBLIC=${2:-8443}
BACKEND=${3:-8783}
"$PY" -c 'import sys; a,b=map(int,sys.argv[1:]); assert a!=b and all(1024<=p<=65535 for p in (a,b))' "$PUBLIC" "$BACKEND"
test ! -e "$UNIT" && test ! -e "$CONF"
test -x "$CADDY"
getent passwd droidlatch-web >/dev/null
for port in 443 "$PUBLIC"; do
    if ss -H -lnt "sport = :$port" | grep -q .; then
        echo "Port $port is already in use; no configuration was changed." >&2
        exit 2
    fi
done

cleanup() {
    rc=$?
    trap - EXIT
    if test "$rc" -ne 0; then
        journalctl -u "$NAME" -n 25 --no-pager -o cat >&2 || :
        systemctl disable --now "$NAME" 2>/dev/null || :
        rm -f "$UNIT" "$CONF"
        systemctl daemon-reload || :
    fi
    exit "$rc"
}
trap cleanup EXIT
cat >"$CONF" <<EOF
{
    admin off
    auto_https disable_redirects
    skip_install_trust
    default_sni $HOST
}
https://$HOST:$PUBLIC {
    tls {
        issuer acme https://acme-v02.api.letsencrypt.org/directory {
            profile shortlived
            disable_http_challenge
        }
    }
    @probe path /._droidlatch-control-edge
    respond @probe 204
    reverse_proxy 127.0.0.1:$BACKEND {
        header_up X-DroidLatch-Client {http.request.remote.host}
    }
}
EOF
chmod 0644 "$CONF"
"$CADDY" adapt --config "$CONF" --adapter caddyfile >/dev/null
cat >"$UNIT" <<EOF
[Unit]
Description=DroidLatch independent HTTPS control edge
After=network-online.target
Wants=network-online.target

[Service]
User=droidlatch-web
Group=droidlatch-web
StateDirectory=droidlatch-control-edge
StateDirectoryMode=0700
Environment=HOME=/var/lib/droidlatch-control-edge
Environment=XDG_DATA_HOME=/var/lib/droidlatch-control-edge
Environment=XDG_CONFIG_HOME=/var/lib/droidlatch-control-edge
ExecStart=$CADDY run --config $CONF --adapter caddyfile
AmbientCapabilities=CAP_NET_BIND_SERVICE
CapabilityBoundingSet=CAP_NET_BIND_SERVICE
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
UMask=0077
Restart=on-failure
RestartSec=4

[Install]
WantedBy=multi-user.target
EOF
chmod 0644 "$UNIT"
systemctl daemon-reload
systemctl start "$NAME"
for i in $(seq 1 24); do
    if curl -fsS --noproxy '*' --connect-timeout 3 --max-time 5 --connect-to "$HOST:$PUBLIC:127.0.0.1:$PUBLIC" "https://$HOST:$PUBLIC/._droidlatch-control-edge" -o /dev/null 2>/dev/null; then
        systemctl enable "$NAME"
        echo PUBLICLY_TRUSTED_IP_CERTIFICATE_READY
        exit 0
    fi
    sleep 3
done
echo "A trusted public IP certificate was not obtained; rolling the separate edge back." >&2
exit 3
