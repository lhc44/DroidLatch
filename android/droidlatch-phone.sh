#!/system/bin/sh
# Root-only controller for the selected test device. No ADB key import and no adbd root.
set -eu
umask 077
BASE=/data/adb/droidlatch
SELF=$BASE/droidlatch-phone.sh
FRPC=$BASE/frpc
CONF=$BASE/frpc.toml
PORT=5555
PID=$BASE/worker.pid
CHILD=$BASE/frpc.pid
BOOT=$BASE/enable-on-boot
LOCK=$BASE/start.lock
WA=
for candidate in /system/bin/wadbd /data/adb/ksu/bin/wadbd /data/adb/ap/bin/wadbd; do
  if [ -x "$candidate" ]; then WA=$candidate; break; fi
done
[ "$(id -u)" = 0 ] || { echo "需要本机 Root 权限" >&2; exit 1; }
[ -d "$BASE" ] || exit 1

worker_pid() {
  [ -f "$PID" ] || return 1
  p=$(cat "$PID")
  case "$p" in ''|*[!0-9]*) return 1;; esac
  cmd=$(tr '\000' ' ' < "/proc/$p/cmdline" 2>/dev/null) || return 1
  case "$cmd" in *"$SELF run "*) printf '%s\n' "$p";; *) return 1;; esac
}

child_pid() {
  [ -f "$CHILD" ] || return 1
  p=$(cat "$CHILD")
  case "$p" in ''|*[!0-9]*) return 1;; esac
  file=$(readlink "/proc/$p/exe" 2>/dev/null) || return 1
  [ "$file" = "$FRPC" ] || return 1
  printf '%s\n' "$p"
}

guard() {
  for family in iptables ip6tables; do
    command -v "$family" >/dev/null 2>&1 || return 1
    if ! "$family" -w -C INPUT ! -i lo -p tcp --dport "$PORT" -m comment --comment DroidLatchADB -j REJECT 2>/dev/null; then
      "$family" -w -I INPUT 1 ! -i lo -p tcp --dport "$PORT" -m comment --comment DroidLatchADB -j REJECT || return 1
    fi
  done
}

auth_ok() {
  [ "$(getprop ro.adb.secure)" = 1 ] && [ "$(getprop service.adb.root)" != 1 ]
}
enable_adb() {
  auth_ok && guard && [ -n "$WA" ] || return 1
  if [ "$(getprop service.adb.tcp.port)" != "$PORT" ] || [ "$(getprop init.svc.adbd)" != running ]; then
    "$WA" on "$PORT" >/dev/null || return 1
  fi
  for attempt in 1 2 3 4 5; do
    if [ "$(getprop service.adb.tcp.port)" = "$PORT" ] && [ "$(getprop init.svc.adbd)" = running ]; then return 0; fi
    sleep 1
  done
  return 1
}
disable_adb() {
  if [ -n "$WA" ] && [ "$(getprop service.adb.tcp.port)" = "$PORT" ]; then
    "$WA" off >/dev/null || return 1
  fi
  [ "$(getprop service.adb.tcp.port)" != "$PORT" ]
}

case "${1:-status}" in
  start)
    [ -x "$FRPC" ] && [ -r "$CONF" ] && [ -s "$BASE/ca.crt" ] && [ -n "$WA" ] || {
      echo "先安装 wadbd、frpc、frpc.toml 和服务器 CA" >&2; exit 2;
    }
    auth_ok || { echo "设备需保留 ADB 密钥认证，且 adbd 不得以 root 运行" >&2; exit 3; }
    if worker_pid >/dev/null; then echo "DroidLatch 已运行"; exit 0; fi
    mkdir "$LOCK" 2>/dev/null || { echo "启动正进行，或上次意外中断留下了 start.lock" >&2; exit 4; }
    trap 'rmdir "$LOCK" 2>/dev/null || :' EXIT
    if worker_pid >/dev/null; then exit 0; fi
    "$FRPC" verify -c "$CONF" >/dev/null
    if ! enable_adb; then
      disable_adb || :
      echo "无法确认固定端口或防火墙，FRP 未启动" >&2
      exit 5
    fi
    if ! command -v nohup >/dev/null 2>&1; then
      disable_adb || :
      echo "本机缺少 nohup，未启动常驻进程" >&2
      exit 6
    fi
    : > "$BASE/worker.log"
    nohup /system/bin/sh "$SELF" run </dev/null >>"$BASE/worker.log" 2>&1 &
    printf '%s\n' "$!" > "$PID"
    sleep 1
    if worker_pid >/dev/null; then echo "守护已启动；远程是否通请在服务器查看"; else disable_adb || :; exit 7; fi
    ;;
  run)
    running=''
    cleanup() {
      if [ -n "$running" ]; then kill -TERM "$running" 2>/dev/null || :; fi
      rm -f "$CHILD" "$PID"
      disable_adb || :
    }
    trap 'exit 0' INT TERM
    trap 'cleanup' EXIT
    delay=2
    while true; do
      if ! enable_adb; then
        echo "设备保护条件不满足，守护退出" >&2
        exit 8
      fi
      "$FRPC" -c "$CONF" >/dev/null 2>&1 &
      running=$!
      printf '%s\n' "$running" > "$CHILD"
      started=$(date +%s)
      while kill -0 "$running" 2>/dev/null; do
        if ! enable_adb; then
          kill -TERM "$running" 2>/dev/null || :
          echo "ADB 或防火墙异常，关闭该 FRP 进程" >&2
          exit 9
        fi
        sleep 15
      done
      wait "$running" 2>/dev/null || :
      running=''
      rm -f "$CHILD"
      now=$(date +%s)
      if [ "$((now - started))" -ge 60 ]; then delay=2; fi
      sleep "$delay"
      if [ "$delay" -lt 30 ]; then delay=$((delay * 2)); fi
    done
    ;;
  stop|rollback)
    if [ "$1" = rollback ]; then rm -f "$BOOT"; fi
    if p=$(worker_pid); then kill -TERM "$p"; fi
    if p=$(child_pid); then kill -TERM "$p"; fi
    for attempt in 1 2 3 4 5; do
      if ! worker_pid >/dev/null && ! child_pid >/dev/null; then break; fi
      sleep 1
    done
    if worker_pid >/dev/null || child_pid >/dev/null; then
      echo "进程仍在退出，请再次检查；不误杀其他进程" >&2
      exit 10
    fi
    disable_adb || { echo "固定 ADB 端口未确认关闭，保留防火墙保护" >&2; exit 11; }
    echo "DroidLatch 的 ADB/FRP 已停止；保留防火墙规则"
    ;;
  enable-boot) touch "$BOOT"; echo "已设置随 Root 引导脚本启动" ;;
  disable-boot) rm -f "$BOOT"; echo "已关闭开机自动启动" ;;
  status)
    if worker_pid >/dev/null; then echo "守护：在线"; else echo "守护：停止"; fi
    if child_pid >/dev/null; then echo "FRP 进程：在线（不代表隧道已连通）"; else echo "FRP 进程：停止"; fi
    printf 'ADB 固定端口属性：%s\n' "$(getprop service.adb.tcp.port)"
    if [ -f "$BOOT" ]; then echo "开机启动：开启"; else echo "开机启动：关闭"; fi
    ;;
  *) echo "用法: $SELF start|stop|status|enable-boot|disable-boot|rollback" >&2; exit 64 ;;
esac
