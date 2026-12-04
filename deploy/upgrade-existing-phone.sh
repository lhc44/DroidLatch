#!/bin/sh
# Upgrade the app. The optional HTTP-control switch changes only that one config flag.
set -eu
umask 077
APP=/opt/droidlatch
PY=$APP/runtime/bin/python3
CONF=/etc/droidlatch/config.json
release=${DROIDLATCH_RELEASE:-existing-phone}
case "$release" in -*|*[!a-z0-9-]*|'') exit 2 ;; esac
BACKUP=/root/droidlatch-$release-backup
test "$(id -u)" -eq 0
test -x "$PY"
exec 9>"$APP/.application-upgrade.lock"
flock -n 9

web_port=$("$PY" -c 'import json,sys; print(int(json.load(open(sys.argv[1])).get("web_port",8780)))' "$CONF")
health() {
    for i in 1 2 3 4 5 6 7 8; do
        if curl -fsS --max-time 2 "http://127.0.0.1:$web_port/healthz"; then
            echo
            return
        fi
        sleep 1
    done
    return 1
}

restore() {
    test -d "$BACKUP/previous-app" || return 1
    if test -f "$BACKUP/previous-config.json"; then
        if ! cmp -s "$CONF" "$BACKUP/previous-config.json" && ! cmp -s "$CONF" "$BACKUP/installed-config.json"; then
            echo "Config changed after deployment; stop and reconcile the HTTP-control flag before rollback." >&2
            return 1
        fi
        config_restore=$(mktemp "$(dirname "$CONF")/.app-rollback.XXXXXXXX")
        install -m 0640 -o root -g droidlatch "$BACKUP/previous-config.json" "$config_restore"
        mv -f "$config_restore" "$CONF"
    fi
    if test -d "$APP/droidlatch"; then
        mv "$APP/droidlatch" "$BACKUP/reversed-app"
    fi
    mv "$BACKUP/previous-app" "$APP/droidlatch"
    systemctl restart droidlatch.service
    health && echo DROIDLATCH_APP_ROLLBACK_OK
}

if test "${1:-}" = "--rollback"; then
    # The old app does not enforce pauses stored by this version.
    "$PY" - "$CONF" <<'PYTHON'
import json, sqlite3, sys
from pathlib import Path
p = Path(sys.argv[1]).resolve()
db = (p.parent / json.loads(p.read_text(encoding="utf-8"))["database"]).resolve()
with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as c:
    table = c.execute("SELECT 1 FROM sqlite_master WHERE name='configured_device_settings'").fetchone()
    if table and c.execute("SELECT 1 FROM configured_device_settings WHERE paused=1").fetchone():
        raise SystemExit("Rollback blocked: the previous app does not enforce the current per-device pause.")
    tombstones = c.execute("SELECT 1 FROM sqlite_master WHERE name='retired_configured_devices'").fetchone()
    if tombstones and c.execute("SELECT 1 FROM retired_configured_devices").fetchone():
        raise SystemExit("Rollback blocked: the previous app would show removed deployment devices again.")
    if c.execute("SELECT 1 FROM grants WHERE fingerprint LIKE 'ADB-SHA256:%' AND state='approved'").fetchone():
        raise SystemExit("Rollback blocked: first revoke active native ADB grants explicitly.")
PYTHON
    restore
    exit
fi

archive=${1:?source ZIP required}
digest=${2:?source ZIP SHA-256 required}
test ! -e "$BACKUP"
printf '%s  %s\n' "$digest" "$archive" | sha256sum -c -
stage=$(mktemp -d "$APP/.application-stage.XXXXXXXX")
candidate=
finish() {
    rc=$?
    trap - EXIT
    if test "$rc" -ne 0 && test -d "$BACKUP/previous-app"; then restore || :; fi
    if test -n "$candidate"; then rm -f "$candidate"; fi
    exit "$rc"
}
trap finish EXIT
unzip -q "$archive" -d "$stage"
cd "$APP"
sha256sum -c "$stage/DroidLatch/rollout-baseline.sha256"
cd "$stage/DroidLatch"
"$PY" -m unittest discover -s tests -v
install -d -m 0700 "$BACKUP"
chmod -R a+rX,go-w "$stage/DroidLatch/droidlatch"
mv "$APP/droidlatch" "$BACKUP/previous-app"
mv "$stage/DroidLatch/droidlatch" "$APP/droidlatch"
cd "$APP"
if test "${DROIDLATCH_ENABLE_HTTP_CONTROL:-0}" = 1; then
    cp -p "$CONF" "$BACKUP/previous-config.json"
    candidate=$(mktemp "$(dirname "$CONF")/.http-control.XXXXXXXX")
    "$PY" - "$CONF" "$candidate" <<'PYTHON'
import json, sys
from pathlib import Path
from urllib.parse import urlsplit
src, dst = map(Path, sys.argv[1:])
cfg = json.loads(src.read_text(encoding="utf-8"))
if cfg.get("allow_insecure_public_http") is not True or urlsplit(cfg["public_origin"]).scheme != "http":
    raise SystemExit("Expected an already enabled public HTTP site")
control = cfg.get("phone_control")
if not control or not Path(control["adb"]).is_file() or not Path(control["adb_key"]).is_file():
    raise SystemExit("Existing ADB control configuration is missing")
control["allow_public_http"] = True
dst.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PYTHON
    chown root:droidlatch "$candidate"
    chmod 0640 "$candidate"
    runuser -u droidlatch -- "$PY" -m droidlatch check-config --config "$candidate"
    cp -p "$candidate" "$BACKUP/installed-config.json"
    mv -f "$candidate" "$CONF"
    echo PUBLIC_HTTP_CONTROL_EXPLICITLY_ENABLED
else
    runuser -u droidlatch -- "$PY" -m droidlatch check-config --config "$CONF"
fi
systemctl restart droidlatch.service
health
systemctl is-active droidlatch droidlatch-web droidlatch-frps droidlatch-visitor
echo DROIDLATCH_APP_DEPLOYED
