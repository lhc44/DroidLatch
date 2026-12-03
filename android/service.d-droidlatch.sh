#!/system/bin/sh
BASE=/data/adb/droidlatch
[ -f "$BASE/enable-on-boot" ] || exit 0
[ ! -f "$BASE/paused" ] || exit 0
[ -x "$BASE/droidlatch-phone.sh" ] || exit 1
(
  for i in $(seq 1 60); do
    if [ "$(getprop sys.boot_completed)" = "1" ]; then
      /system/bin/sh "$BASE/droidlatch-phone.sh" boot >"$BASE/boot.log" 2>&1
      exit $?
    fi
    sleep 2
  done
  echo "未在时限内完成开机；本次没有自动开放 ADB" > "$BASE/boot.log"
  exit 1
) &
