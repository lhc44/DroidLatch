#!/bin/sh
# Close access while retaining DB/configuration. Does not remove any user accounts.
set -eu
[ "$(id -u)" -eq 0 ] || { echo "Run locally as root on the VPS." >&2; exit 1; }
case "${1:---no-ssh}" in --no-ssh|--ssh) ;; *) echo "Usage: $0 [--no-ssh|--ssh]" >&2; exit 64 ;; esac
for unit in droidlatch.service droidlatch-adb-control.service droidlatch-visitor.service droidlatch-frps.service; do
  if systemctl cat "$unit" >/dev/null 2>&1; then systemctl disable --now "$unit"; fi
done
if [ "${1:---no-ssh}" = --ssh ] && [ -e /etc/ssh/sshd_config.d/60-droidlatch.conf ]; then
  if [ -e /etc/ssh/sshd_config.d/60-droidlatch.conf.disabled ]; then
    echo "Both active and backup SSH snippets exist. Services are stopped; resolve files before reloading SSH." >&2
    exit 1
  fi
  mv /etc/ssh/sshd_config.d/60-droidlatch.conf /etc/ssh/sshd_config.d/60-droidlatch.conf.disabled
  if ! /usr/sbin/sshd -t; then
    mv /etc/ssh/sshd_config.d/60-droidlatch.conf.disabled /etc/ssh/sshd_config.d/60-droidlatch.conf
    echo "Underlying sshd validation failed; original snippet restored; ADB services remain stopped." >&2
    exit 1
  fi
  if systemctl is-active --quiet ssh.service; then systemctl reload ssh.service
  elif systemctl is-active --quiet sshd.service; then systemctl reload sshd.service; fi
fi
printf '%s\n' "DroidLatch access is off. Database, certificates and configuration were kept."
