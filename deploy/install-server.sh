#!/bin/sh
# Installs code and unit files on a Linux VPS without starting services or altering sshd.
set -eu
[ "$(id -u)" -eq 0 ] || { echo "Run locally as root on the VPS." >&2; exit 1; }
case "${1:---tls}" in
  --tls) accounts='droidlatch droidfrp'; template='config.tls.example.json' ;;
  --ssh) accounts='droidlatch droidkeys droidlink droidfrp'; template='config.example.json' ;;
  *) echo "Usage: $0 [--tls|--ssh]" >&2; exit 64 ;;
esac
SRC=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
[ -f "$SRC/droidlatch/__main__.py" ] || exit 1
python3 -c 'import sys; assert sys.version_info >= (3, 11)'
for user in $accounts; do
  if ! id "$user" >/dev/null 2>&1; then
    useradd --system --user-group --no-create-home --home-dir /var/lib/"$user" --shell /usr/sbin/nologin "$user"
  fi
done
getent group droidlatch-keys >/dev/null || groupadd --system droidlatch-keys
if [ "$template" = config.example.json ]; then usermod -a -G droidlatch-keys droidkeys; fi
install -d -m 0755 -o root -g root /opt/droidlatch /opt/droidlatch/droidlatch /opt/droidlatch/droidlatch/assets /opt/droidlatch/deploy
for source in "$SRC"/droidlatch/*.py; do install -m 0644 -o root -g root "$source" /opt/droidlatch/droidlatch/; done
for source in "$SRC"/droidlatch/assets/*; do install -m 0644 -o root -g root "$source" /opt/droidlatch/droidlatch/assets/; done
install -m 0644 -o root -g root "$SRC/deploy/ssh-keys.py" /opt/droidlatch/deploy/
install -d -m 0750 -o root -g droidlatch /etc/droidlatch
install -d -m 0750 -o droidlatch -g droidlatch /var/lib/droidlatch
install -d -m 2750 -o droidlatch -g droidlatch-keys /var/lib/droidlatch-keys
install -d -m 0750 -o root -g droidfrp /etc/frp
for f in "$SRC"/deploy/systemd/*.service; do install -m 0644 -o root -g root "$f" /etc/systemd/system/; done
if [ ! -e /etc/droidlatch/config.json ]; then
  install -m 0640 -o root -g droidlatch "$SRC/deploy/$template" /etc/droidlatch/config.json
fi
systemctl daemon-reload
printf '%s\n' "Files installed; no service started, no SSH configuration changed. Complete docs/deployment.md."
