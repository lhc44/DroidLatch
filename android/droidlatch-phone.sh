#!/system/bin/sh
# Root-only controller: leave Android ADB key authentication enabled.
set -eu
umask 077
BASE=/data/adb/droidlatch
SELF=$BASE/droidlatch-phone.sh
FRPC=$BASE/frpc
CONF=$BASE/frpc.toml
PORT=5555
PID=$BASE/worker.pid
CHILD=$BASE/frpc.pid
SUP=$BASE/supervisor.pid
BOOT=$BASE/enable-on-boot
PAUSED=$BASE/paused
WAKELOCK_FLAG=$BASE/keep-awake
WAKELOCK_NAME=droidlatch_frpc
SHELL_BIN=/system/bin/sh
MAGISK_BB=/data/adb/magisk/busybox
WA=
for candidate in /system/bin/wadbd /data/adb/ksu/bin/wadbd /data/adb/ap/bin/wadbd; do
  if [ -x "$candidate" ]; then WA=$candidate; break; fi
done
[ "$(id -u)" = 0 ] || { echo "需要本机 Root 权限" >&2; exit 1; }
[ -d "$BASE" ] || exit 1

pid_from() {
  [ -f "$1" ] || return 1
  p=$(cat "$1") || return 1
  case "$p" in ''|0|1|*[!0-9]*) return 1;; esac
  printf '%s\n' "$p"
}
script_pid() {
  p=$(pid_from "$1") || return 1
  cmd=$(tr '\000' ' ' 2>/dev/null < "/proc/$p/cmdline") || return 1
  [ "$cmd" = "$SHELL_BIN $SELF $2 " ] || return 1
  printf '%s\n' "$p"
}
worker_pid() { script_pid "$PID" run; }
supervisor_pid() { script_pid "$SUP" supervise; }
child_pid() {
  p=$(pid_from "$CHILD") || return 1
  cmd=$(tr '\000' ' ' 2>/dev/null < "/proc/$p/cmdline") || return 1
  if [ "$cmd" = "$SHELL_BIN $SELF relay " ]; then printf '%s\n' "$p"; return 0; fi
  file=$(readlink "/proc/$p/exe" 2>/dev/null) || return 1
  [ "$file" = "$FRPC" ] || return 1
  [ "$cmd" = "$FRPC -c $CONF " ] || return 1
  printf '%s\n' "$p"
}

flock_fd() {
  # Android mksh marks persistent descriptors close-on-exec unless passed explicitly.
  if [ -x "$MAGISK_BB" ]; then "$MAGISK_BB" flock "$@" 8>&8; else flock "$@" 8>&8; fi
}
lock() {
  exec 8>"$BASE/control.lock"
  for attempt in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
    if flock_fd -n -x 8 2>/dev/null; then return 0; fi
    sleep 1
  done
  echo "控制锁忙，或缺少 Magisk BusyBox 的 flock" >&2
  return 1
}
unlock() { exec 8>&-; }
put_pid() { printf '%s\n' "$2" > "$1.tmp"; mv -f "$1.tmp" "$1"; }

stop_process() {
  first=$("$1") || return 0
  kill -TERM "$first" 2>/dev/null || :
  for attempt in 1 2 3; do
    current=$("$1") || return 0
    [ "$current" = "$first" ] || return 1
    sleep 1
  done
  current=$("$1") || return 0
  [ "$current" = "$first" ] || return 1
  kill -KILL "$first" 2>/dev/null || :
  sleep 1
  ! "$1" >/dev/null
}

files_ok() { [ -x "$FRPC" ] && [ -r "$CONF" ] && [ -s "$BASE/ca.crt" ]; }

acquire_wakelock() {
  if [ -f "$WAKELOCK_FLAG" ] && [ -w /sys/power/wake_lock ]; then
    printf '%s\n' "$WAKELOCK_NAME" > /sys/power/wake_lock 2>/dev/null || :
  fi
}
release_wakelock() {
  if [ -w /sys/power/wake_unlock ]; then
    printf '%s\n' "$WAKELOCK_NAME" > /sys/power/wake_unlock 2>/dev/null || :
  fi
}

log_note() {
  if [ -f "$BASE/worker.log" ] && [ "$(wc -c < "$BASE/worker.log")" -ge 65536 ]; then
    mv -f "$BASE/worker.log" "$BASE/worker.log.1"
  fi
  printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$BASE/worker.log"
}

guard() {
  for family in iptables ip6tables; do
    command -v "$family" >/dev/null 2>&1 || return 1
    if ! "$family" -w 2 -C INPUT ! -i lo -p tcp --dport "$PORT" -m comment --comment DroidLatchADB -j REJECT 2>/dev/null; then
      "$family" -w 2 -I INPUT 1 ! -i lo -p tcp --dport "$PORT" -m comment --comment DroidLatchADB -j REJECT || return 1
    fi
  done
}

auth_ok() {
  [ "$(getprop ro.adb.secure)" = 1 ] && [ "$(getprop service.adb.root)" != 1 ]
}
listener_ok() {
  sockets=$(ss -lnt 2>/dev/null) || return 1
  printf '%s\n' "$sockets" | awk -v port="$PORT" '$4 ~ (":" port "$") {found=1} END {exit !found}'
}
enable_adb() {
  auth_ok && guard || return 1
  if [ "$(getprop service.adb.tcp.port)" != "$PORT" ] || [ "$(getprop init.svc.adbd)" != running ]; then
    if [ -n "$WA" ]; then
      # Some wadbd versions return the result of an optional notification rather than adbd startup.
      if ! "$WA" on "$PORT" >/dev/null; then log_note "wadbd 返回非零；继续核对 adbd 的实际监听"; fi
    else
      setprop service.adb.tcp.port "$PORT" || return 1
      stop adbd 2>/dev/null || :
      start adbd || return 1
    fi
  fi
  for attempt in 1 2 3 4 5; do
    if [ "$(getprop service.adb.tcp.port)" = "$PORT" ] && [ "$(getprop init.svc.adbd)" = running ] && listener_ok; then return 0; fi
    sleep 1
  done
  log_note "固定端口未就绪：port=$(getprop service.adb.tcp.port) adbd=$(getprop init.svc.adbd)"
  return 1
}
disable_adb() {
  if [ "$(getprop service.adb.tcp.port)" = "$PORT" ]; then
    if [ -n "$WA" ]; then
      "$WA" off >/dev/null || return 1
    else
      setprop service.adb.tcp.port -1 || return 1
      stop adbd 2>/dev/null || :
      start adbd || return 1
    fi
  fi
  [ "$(getprop service.adb.tcp.port)" != "$PORT" ]
}

case "${1:-status}" in
  start|boot)
    lock
    if [ "$1" = boot ] && { [ ! -f "$BOOT" ] || [ -f "$PAUSED" ]; }; then exit 0; fi
    files_ok || { echo "先确认 frpc、frpc.toml 和服务器 CA" >&2; exit 2; }
    auth_ok || { echo "设备需保留 ADB 密钥认证，且 adbd 不得以 root 运行" >&2; exit 3; }
    if supervisor_pid >/dev/null && [ ! -f "$PAUSED" ]; then echo "DroidLatch 已运行"; exit 0; fi
    command -v nohup >/dev/null 2>&1 || { echo "本机缺少 nohup" >&2; exit 6; }
    "$FRPC" verify -c "$CONF"
    guard || { echo "IPv4/IPv6 防火墙未就绪，FRP 未启动" >&2; exit 5; }
    if [ -f "$PAUSED" ]; then stop_process supervisor_pid || exit 10; fi
    rm -f "$PAUSED"
    nohup "$SHELL_BIN" "$SELF" supervise 8>&- </dev/null >/dev/null 2>&1 &
    put_pid "$SUP" "$!"
    echo "已请求启动；请用 status 和服务器的手机状态确认"
    ;;
  supervise)
    delay=2
    while :; do
      if ! lock; then unlock; sleep 5; continue; fi
      if [ -f "$PAUSED" ] || [ "$(supervisor_pid || :)" != "$$" ]; then exit 0; fi
      if child_pid >/dev/null && worker_pid >/dev/null; then
        delay=2
        interval=15
      elif stop_process worker_pid && stop_process child_pid; then
        rm -f "$PID" "$CHILD"
        if files_ok && enable_adb; then
          "$SHELL_BIN" "$SELF" run 8>&- </dev/null >/dev/null 2>&1 &
          put_pid "$PID" "$!"
          log_note "已启动或恢复内部守护"
        else
          disable_adb || :
          log_note "ADB 鉴权或防火墙未就绪，本次不启动 FRP"
        fi
        interval=$delay
        if [ "$delay" -lt 32 ]; then delay=$((delay * 2)); fi
      else
        disable_adb || :
        log_note "旧进程尚未退出，本次不启动 FRP"
        interval=15
      fi
      unlock
      sleep "$interval"
    done
    ;;
  run)
    lock
    if [ -f "$PAUSED" ] || [ "$(worker_pid || :)" != "$$" ] || ! supervisor_pid >/dev/null; then exit 0; fi
    if ! enable_adb; then disable_adb || :; exit 8; fi
    acquire_wakelock
    "$SHELL_BIN" "$SELF" relay 8>&- </dev/null >/dev/null 2>&1 &
    running=$!
    put_pid "$CHILD" "$running"
    unlock
    while kill -0 "$running" 2>/dev/null; do
      if [ -f "$WAKELOCK_FLAG" ]; then acquire_wakelock; else release_wakelock; fi
      if ! enable_adb; then
        stop_process child_pid || :
        disable_adb || :
        release_wakelock
        log_note "ADB 鉴权或防火墙异常，FRP 已收到停止请求"
        exit 9
      fi
      sleep 15
    done
    wait "$running" 2>/dev/null || :
    release_wakelock
    ;;
  relay)
    # Wait for the worker to publish this PID before exec, so an interrupted spawn cannot leak a relay.
    lock
    if [ -f "$PAUSED" ] || [ "$(pid_from "$CHILD" || :)" != "$$" ] || ! worker_pid >/dev/null; then exit 0; fi
    unlock
    exec "$FRPC" -c "$CONF"
    ;;
  stop|rollback)
    lock
    touch "$PAUSED"
    if [ "$1" = rollback ]; then rm -f "$BOOT"; fi
    ok=0
    stop_process supervisor_pid || ok=10
    stop_process worker_pid || ok=10
    stop_process child_pid || ok=10
    disable_adb || ok=11
    release_wakelock
    if [ "$ok" != 0 ]; then echo "已写入停用标记，但未确认全部停止；防火墙保留" >&2; exit "$ok"; fi
    rm -f "$SUP" "$PID" "$CHILD"
    echo "DroidLatch 已停用，重启后也不会自行恢复；start 可恢复"
    ;;
  enable-boot) lock; touch "$BOOT"; echo "已启用随 Root 引导启动；不会取消手动停用" ;;
  disable-boot) lock; rm -f "$BOOT"; echo "已关闭开机自动启动" ;;
  enable-wakelock) lock; touch "$WAKELOCK_FLAG"; if child_pid >/dev/null; then acquire_wakelock; fi; echo "已开启内核保活锁（息屏不休眠，防止 frpc 断联）" ;;
  disable-wakelock) lock; rm -f "$WAKELOCK_FLAG"; release_wakelock; echo "已关闭内核保活锁（恢复系统默认休眠）" ;;
  status)
    if [ -f "$PAUSED" ]; then echo "本机开关：已停用"; else echo "本机开关：未停用"; fi
    if supervisor_pid >/dev/null; then echo "外层监督：运行中"; else echo "外层监督：停止"; fi
    if worker_pid >/dev/null; then echo "内部守护：运行中"; else echo "内部守护：停止"; fi
    if child_pid >/dev/null; then echo "FRP 进程：运行中（不代表隧道已连通）"; else echo "FRP 进程：停止"; fi
    printf 'ADB 固定端口属性：%s\n' "$(getprop service.adb.tcp.port)"
    if [ -f "$BOOT" ]; then echo "开机启动：开启"; else echo "开机启动：关闭"; fi
    if [ -f "$WAKELOCK_FLAG" ]; then echo "内核保活锁：开启"; else echo "内核保活锁：关闭"; fi
    ;;
  *) echo "用法：$SELF start|stop|status|enable-boot|disable-boot|enable-wakelock|disable-wakelock|rollback" >&2; exit 64 ;;
esac
