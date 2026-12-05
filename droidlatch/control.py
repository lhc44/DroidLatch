"""Admin-only screen and bounded input via a separate loopback ADB server."""
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
import os
import queue
import re
import socket
import struct
import subprocess
import threading
import time

from .store import PolicyError
from .screen_mp4 import stream_audio_mp4, stream_mp4
from .scrcpy import LiveControlClosed, Scrcpy, select_camera_facing, select_video_profile, valid_server


PNG = b"\x89PNG\r\n\x1a\n"
MAX_SCREEN_BYTES = 18 * 1024 * 1024
KEYS = {"back": "KEYCODE_BACK", "home": "KEYCODE_HOME", "wake": "KEYCODE_WAKEUP", "sleep": "KEYCODE_SLEEP"}

VIEW_IDLE_SECONDS = 24
VIEW_REPLACE_SECONDS = 5

@dataclass
class VideoLease:
    owner: str
    view: str
    expires: float = field(default_factory=lambda: time.monotonic() + VIEW_IDLE_SECONDS)
    stop: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)
    link: Scrcpy | None = None



def input_argv(args):
    action = args.get("operation")
    if action in KEYS:
        return ["shell", "input", "keyevent", KEYS[action]]
    if action not in {"tap", "swipe"}:
        raise PolicyError("未知手机操作")
    names = ("x", "y") if action == "tap" else ("x", "y", "x2", "y2", "duration")
    values = []
    for key in names:
        value = args.get(key, "")
        if not (value.isascii() and value.isdigit() and 1 <= len(value) <= 5):
            raise PolicyError("坐标或持续时间不正确")
        n = int(value)
        if not (0 <= n <= 10000 if key != "duration" else 80 <= n <= 900):
            raise PolicyError("坐标或持续时间超出范围")
        values.append(str(n))
    return ["shell", "input", action, *values]


class PhoneControl:
    def __init__(self, config, popen=subprocess.Popen):
        self.base = [str(config.adb), "-H", "127.0.0.1", "-P", str(config.adb_port)]
        self.env = dict(os.environ)
        for key in ("ADB_SERVER_SOCKET", "ANDROID_ADB_SERVER_ADDRESS", "ANDROID_ADB_SERVER_PORT", "ANDROID_SERIAL"):
            self.env.pop(key, None)
        self.env["ADB_VENDOR_KEYS"] = str(config.adb_key)
        self.popen = popen
        self.lock = threading.RLock()
        self.slots = threading.BoundedSemaphore(2)
        self.enabled = False
        self.blocked = frozenset()
        self.children = {}
        self.active_devices = set()
        self.preview_locks = {}
        self.ready_until = {}
        self.live_devices = {}
        self.live_slots = threading.BoundedSemaphore(2)
        self.camera_devices = {}
        self.camera_slots = threading.BoundedSemaphore(2)
        self.mic_devices = {}
        self.mic_slots = threading.BoundedSemaphore(2)
        self.ffmpeg = os.environ.get("DROIDLATCH_FFMPEG", "")
        self.scrcpy_server = os.environ.get("DROIDLATCH_SCRCPY_SERVER", "")
        self.direct_video = os.environ.get("DROIDLATCH_LEGACY_VIDEO_MUX") != "1"
        server_ok = valid_server(self.scrcpy_server)
        self.video_available = (self.direct_video or os.path.isabs(self.ffmpeg)) and server_ok
        self.camera_available = server_ok
        self.mic_available = server_ok

    def set_enabled(self, enabled):
        with self.lock:
            self.enabled = bool(enabled)
            self._stop_blocked()

    def set_blocked(self, devices):
        with self.lock:
            self.blocked = frozenset(devices)
            self._stop_blocked()

    def _stop_blocked(self):
        for table in (self.live_devices, self.camera_devices, self.mic_devices):
            for ident, lease in table.items():
                if not self.enabled or ident in self.blocked:
                    lease.stop.set()
        for child, ident in self.children.items():
            if not self.enabled or ident in self.blocked:
                try:
                    child.kill()
                except OSError:
                    pass

    def _run(self, ident, argv, timeout=5, *, input_data=None):
        with self.lock:
            if not self.enabled:
                raise PolicyError("手机控制已关闭")
            if ident in self.blocked:
                raise PolicyError("这台手机已暂停远程访问")
            try:
                p = self.popen(self.base + argv, stdin=subprocess.PIPE if input_data is not None else subprocess.DEVNULL,
                               stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, env=self.env)
            except OSError:
                raise PolicyError("服务器 ADB 未配置或无法启动") from None
            self.children[p] = ident
        try:
            if input_data is None:
                out, _ = p.communicate(timeout=timeout)
            else:
                out, _ = p.communicate(input=input_data, timeout=timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()
            raise PolicyError("手机没有响应；请检查网络或调试授权") from None
        finally:
            with self.lock:
                self.children.pop(p, None)
        return p.returncode, out

    @contextmanager
    def _operation(self, ident):
        if not self.slots.acquire(False):
            raise PolicyError("手机控制正忙，请稍后重试")
        try:
            with self.lock:
                if ident in self.active_devices:
                    raise PolicyError("这台手机有操作正在进行，请稍后重试")
                self.active_devices.add(ident)
            try:
                yield
            finally:
                with self.lock:
                    self.active_devices.remove(ident)
        finally:
            self.slots.release()

    def _state(self, ident, address):
        code, output = self._run(ident, ["devices"])
        if code:
            raise PolicyError("服务器 ADB 服务未响应")
        for line in output.splitlines():
            fields = line.split()
            if len(fields) >= 2 and fields[0] == address.encode("ascii"):
                return fields[1]
        return None

    def _require_ready(self, device, state):
        if state == b"device":
            return
        if state == b"unauthorized":
            if device.transport == "legacy":
                raise PolicyError("手机尚未授权网页控制。请解锁手机，确认「允许 USB 调试」；没弹窗可点「重新请求手机授权」。")
            raise PolicyError("手机尚未与服务器的 ADB 配对。请先完成「无线调试配对」。")
        if state == b"offline":
            raise PolicyError("手机的 ADB 会话目前离线，请检查无线调试和手机网络。")
        if device.transport == "native-tls":
            raise PolicyError("ADB 通道可达也不代表已授权。请确认手机无线调试已开启，并在「无线调试配对」完成配对。")
        raise PolicyError("服务器未连上手机。请检查调试通道和手机网络，再重试。")

    def request_authorization(self, device):
        if device.transport != "legacy":
            raise PolicyError("原生无线调试需先完成配对，不能通过这个按钮申请。")
        address = f"127.0.0.1:{device.port}"
        with self._operation(device.id):
            state = self._state(device.id, address)
            if state == b"device":
                return True
            if state is not None:
                self._run(device.id, ["disconnect", address])
            self._run(device.id, ["connect", address])
            state = self._state(device.id, address)
            if state in (b"unauthorized", b"offline"):
                return False
            self._require_ready(device, state)
            return True

    def pair(self, device, pairing_code):
        port = device.bridge.pair_port if device.bridge else None
        if device.transport != "native-tls" or not port or not 1024 <= port <= 65535:
            raise PolicyError("这台设备没有由 DroidLatch 管理的临时配对通道")
        if not re.fullmatch(r"[0-9]{6}", pairing_code):
            raise PolicyError("请填写手机无线调试弹窗中的 6 位配对码")
        with self._operation(device.id):
            address = f"127.0.0.1:{device.port}"
            if self._state(device.id, address) == b"device":
                return
            # Read the one-time code on stdin, not argv, and never return raw ADB output.
            status, output = self._run(device.id, ["pair", f"127.0.0.1:{port}"], timeout=8,
                                       input_data=(pairing_code + "\n").encode("ascii"))
            if status or b"Successfully paired to " not in output:
                raise PolicyError("配对未成功。请保持手机配对弹窗打开，确认 APK 的临时配对桥接已开启且配对码没过期，再试一次。")
            if self._state(device.id, address) in (b"offline", b"unauthorized"):
                self._run(device.id, ["disconnect", address])

    def _device(self, device, cmd, *, timeout=5):
        address = f"127.0.0.1:{device.port}"
        serial = ["-s", address]
        with self._operation(device.id):
            state = self._state(device.id, address)
            if state is None or state == b"offline":
                self._run(device.id, ["connect", address])
                state = self._state(device.id, address)
            self._require_ready(device, state)
            code, output = self._run(device.id, serial + cmd, timeout=timeout)
            if code:
                raise PolicyError("操作没有完成；请刷新手机状态")
            return output

    def _preview_ready(self, device, permitted):
        # ADB may still report "device" for a tunnel which no longer carries shell traffic.
        # Probe with no side effects before starting capture. Only reconnect our dedicated ADB
        # server's device transport; never retry a user input operation.
        address = f"127.0.0.1:{device.port}"
        with self.lock:
            probe_lock = self.preview_locks.setdefault(device.id, threading.Lock())
        with probe_lock:
            has_live = (device.id in self.live_devices or device.id in self.camera_devices
                        or device.id in self.mic_devices)
            if has_live and time.monotonic() < self.ready_until.get(device.id, 0):
                return
            for attempt in range(2):
                if not permitted():
                    raise PolicyError("实时画面已停止")
                state = self._state(device.id, address)
                if state is None or state == b"offline":
                    if state == b"offline":
                        self._run(device.id, ["disconnect", address], timeout=2)
                    self._run(device.id, ["connect", address], timeout=5)
                    state = self._state(device.id, address)
                self._require_ready(device, state)
                try:
                    code, data = self._run(device.id, ["-s", address, "shell", "echo", "droidlatch-ready"], timeout=3)
                    if not code and data.strip() == b"droidlatch-ready":
                        self.ready_until[device.id] = time.monotonic() + 15
                        return
                except PolicyError:
                    if not permitted():
                        raise
                if attempt == 0 and permitted():
                    self._run(device.id, ["disconnect", address], timeout=2)
            self.ready_until.pop(device.id, None)
            raise PolicyError("手机 ADB 显示已连接，但没有响应，请检查手机桥接与网络")

    def _lease_action(self, table, ident, owner, view, *, stop=False):
        with self.lock:
            lease = table.get(ident)
            if (not lease or lease.owner != owner or lease.view != view or
                    lease.stop.is_set() or time.monotonic() >= lease.expires):
                return False
            if stop:
                lease.stop.set()
            else:
                lease.expires = time.monotonic() + VIEW_IDLE_SECONDS
            return True

    def video_lease_action(self, ident, owner, view, *, stop=False):
        return self._lease_action(self.live_devices, ident, owner, view, stop=stop)

    def camera_lease_action(self, ident, owner, view, *, stop=False):
        return self._lease_action(self.camera_devices, ident, owner, view, stop=stop)

    def mic_lease_action(self, ident, owner, view, *, stop=False):
        return self._lease_action(self.mic_devices, ident, owner, view, stop=stop)

    @contextmanager
    def _media_lease(self, table, slots, ident, owner, view, *, active_msg, busy_msg):
        with self.lock:
            current = table.get(ident)
            if current:
                if current.owner != owner:
                    raise PolicyError(active_msg)
                # Refresh or camera flip by the same session retires the old capture first.
                current.stop.set()
        if current and not current.done.wait(VIEW_REPLACE_SECONDS):
            raise PolicyError("旧会话正在释放，请稍后重试")
        with self.lock:
            if ident in table or not slots.acquire(False):
                raise PolicyError(busy_msg)
            lease = VideoLease(owner, view)
            table[ident] = lease
        try:
            yield lease
        finally:
            with self.lock:
                table.pop(ident, None)
                slots.release()
                lease.done.set()

    @contextmanager
    def _video_lease(self, ident, owner, view):
        with self._media_lease(
            self.live_devices, self.live_slots, ident, owner, view,
            active_msg="这台手机已有实时画面", busy_msg="实时画面正忙",
        ) as lease:
            yield lease

    @contextmanager
    def camera(self, device, permitted, *, owner="", view="", facing="back", profile="balanced", kbps=""):
        """Independent silent camera preview stream; never touches screen or mic leases."""
        if not self.camera_available:
            raise PolicyError("此服务器没有配置 scrcpy 摄像头预览")
        facing = select_camera_facing(facing)
        _, fps, _ = select_video_profile(profile, kbps)
        with self._media_lease(
            self.camera_devices, self.camera_slots, device.id, owner, view,
            active_msg="这台手机已有摄像头预览会话", busy_msg="摄像头预览正忙",
        ) as lease:
            def allowed():
                return (not lease.stop.is_set() and self.enabled and device.id not in self.blocked
                        and time.monotonic() < lease.expires and permitted())
            adb = [*self.base, "-s", f"127.0.0.1:{device.port}"]
            link = None
            try:
                self._preview_ready(device, allowed)
                first = None
                raw_stream = None
                for attempt in range(2):
                    link = Scrcpy(adb, self.env, self.scrcpy_server, lease.stop, allowed)
                    try:
                        link.start_camera(facing, profile, kbps=kbps)
                        with self.lock:
                            if not allowed():
                                raise PolicyError("摄像头预览已停止")
                            self.children[link.process] = device.id
                            lease.link = link
                        raw_stream = stream_mp4(
                            link.video, fps, allowed,
                            first_frame_timeout=7 if attempt == 0 else 18,
                        )
                        first = next(raw_stream, None)
                        if first is not None:
                            break
                        raise PolicyError("手机没有返回摄像头画面")
                    except PolicyError:
                        with self.lock:
                            lease.link = None
                            if link.process:
                                self.children.pop(link.process, None)
                        link.close()
                        link = None
                        if attempt == 0 and allowed():
                            # Reactive one-shot wake when a Dozing phone fails to start Camera2; never polls screen state.
                            with suppress(PolicyError, OSError):
                                self._run(device.id, ["-s", f"127.0.0.1:{device.port}", "shell", "input", "keyevent", "KEYCODE_WAKEUP"], timeout=4)
                            lease.stop.wait(.8)
                            if allowed():
                                continue
                        raise

                def body():
                    yield first
                    yield from raw_stream

                with suppress(OSError):
                    yield body()
            finally:
                lease.stop.set()
                with self.lock:
                    lease.link = None
                    if link and link.process:
                        self.children.pop(link.process, None)
                if link:
                    link.close()

    @contextmanager
    def mic(self, device, permitted, *, owner="", view=""):
        """Independent live microphone audio stream; never touches screen or camera leases."""
        if not self.mic_available:
            raise PolicyError("此服务器没有配置 scrcpy 麦克风收音")
        with self._media_lease(
            self.mic_devices, self.mic_slots, device.id, owner, view,
            active_msg="这台手机已有麦克风收音会话", busy_msg="麦克风收音正忙",
        ) as lease:
            def allowed():
                return (not lease.stop.is_set() and self.enabled and device.id not in self.blocked
                        and time.monotonic() < lease.expires and permitted())
            adb = [*self.base, "-s", f"127.0.0.1:{device.port}"]
            link = Scrcpy(adb, self.env, self.scrcpy_server, lease.stop, allowed)
            try:
                self._preview_ready(device, allowed)
                link.start_mic()
                with self.lock:
                    if not allowed():
                        raise PolicyError("麦克风收音已停止")
                    self.children[link.process] = device.id
                    lease.link = link
                with suppress(OSError):
                    yield stream_audio_mp4(link.audio, allowed)
            finally:
                lease.stop.set()
                with self.lock:
                    lease.link = None
                    if link.process:
                        self.children.pop(link.process, None)
                link.close()

    @contextmanager
    def video(self, device, permitted, *, owner="", view="", profile="balanced", kbps=""):
        """A bounded, silent screen stream; no screen or audio files on either host."""
        if not self.video_available:
            raise PolicyError("此服务器没有配置 scrcpy 实时画面")
        _, fps, _ = select_video_profile(profile, kbps)
        with self._video_lease(device.id, owner, view) as lease:
            capture = self._framed_video_capture if self.direct_video else self._video_capture
            with capture(device, permitted, lease, profile, kbps, fps) as stream:
                yield stream

    @contextmanager
    def _framed_video_capture(self, device, permitted, lease, profile, kbps, fps):
        def allowed():
            return (not lease.stop.is_set() and self.enabled and device.id not in self.blocked
                    and time.monotonic() < lease.expires and permitted())
        adb = [*self.base, "-s", f"127.0.0.1:{device.port}"]
        link = Scrcpy(adb, self.env, self.scrcpy_server, lease.stop, allowed)
        try:
            self._preview_ready(device, allowed)
            link.start(profile, kbps=kbps, framed=True)
            with self.lock:
                if not allowed():
                    raise PolicyError("实时画面已停止")
                self.children[link.process] = device.id
                lease.link = link
            with suppress(OSError):
                yield stream_mp4(link.video, fps, allowed)
        finally:
            lease.stop.set()
            with self.lock:
                lease.link = None
                if link.process:
                    self.children.pop(link.process, None)
            link.close()

    def video_input(self, device, owner, view, operation, args):
        with self.lock:
            lease = self.live_devices.get(device.id)
            now = time.monotonic()
            if (not lease or lease.owner != owner or lease.view != view or not lease.link or
                    lease.stop.is_set() or not self.enabled or device.id in self.blocked or now >= lease.expires):
                raise LiveControlClosed("当前触控连接已释放")
            lease.expires = now + VIEW_IDLE_SECONDS
            link = lease.link
        return link.apply(operation, args)

    @contextmanager
    def _video_capture(self, device, permitted, lease, profile, kbps, fps):
        ident = device.id
        stop = lease.stop

        def allowed():
            return (not stop.is_set() and self.enabled and ident not in self.blocked
                    and time.monotonic() < lease.expires and permitted())

        adb = [*self.base, "-s", f"127.0.0.1:{device.port}"]
        link = Scrcpy(adb, self.env, self.scrcpy_server, stop, allowed)
        threads = []
        mux = None
        chunks = queue.Queue(maxsize=6)
        try:
            self._preview_ready(device, allowed)
            if not allowed():
                raise PolicyError("当前没有实时画面权限")
            link.start(profile, kbps=kbps)
            with self.lock:
                if not allowed():
                    raise PolicyError("当前没有实时画面权限")
                self.children[link.process] = ident
                lease.link = link
                # The raw stream has no timestamps. Arrival wall-clock time creates holes after idle
                # screens or network bursts. Generate a continuous media timeline without re-encoding.
                ticks = f"round(1/({fps}*TB))"
                mux = self.popen([self.ffmpeg, "-hide_banner", "-loglevel", "error",
                                  "-fflags", "+genpts", "-framerate", str(fps),
                                  "-probesize", "4096", "-analyzeduration", "1", "-f", "h264",
                                  "-i", "pipe:0", "-map", "0:v:0", "-an", "-c:v", "copy",
                                  "-bsf:v", f"setts=ts=N*{ticks}:duration={ticks}",
                                  "-movflags", "+empty_moov+default_base_moof+frag_every_frame",
                                  "-flush_packets", "1", "-f", "mp4", "pipe:1"],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                self.children[mux] = ident

            def input_packets():
                try:
                    while allowed():
                        try:
                            data = link.video.recv(32768)
                        except socket.timeout:
                            continue
                        if not data:
                            break
                        mux.stdin.write(data)
                        mux.stdin.flush()
                except (OSError, ValueError):
                    pass
                finally:
                    with suppress(OSError, ValueError):
                        mux.stdin.close()

            def output_packets():
                try:
                    while allowed():
                        data = mux.stdout.read1(32768)
                        if not data:
                            break
                        while allowed():
                            try:
                                chunks.put(data, timeout=.25)
                                break
                            except queue.Full:
                                continue
                except (OSError, ValueError):
                    pass

            threads = [threading.Thread(target=f, daemon=True) for f in (input_packets, output_packets)]
            for t in threads:
                t.start()

            def body():
                started = time.monotonic()
                has_data = False
                while allowed():
                    try:
                        packet = chunks.get(timeout=.4)
                    except queue.Empty:
                        if not threads[1].is_alive() or (not has_data and time.monotonic() - started > 8):
                            return
                        continue
                    if not allowed():
                        return
                    has_data = True
                    yield packet

            yield body()
        except OSError:
            raise PolicyError("无法启动视频封装，请检查 FFmpeg") from None
        finally:
            stop.set()
            with self.lock:
                lease.link = None
                if mux:
                    with suppress(OSError):
                        mux.kill()
                    self.children.pop(mux, None)
                if link.process:
                    self.children.pop(link.process, None)
            link.close()
            if mux:
                with suppress(OSError, subprocess.TimeoutExpired):
                    mux.wait(timeout=1)
            for t in threads:
                t.join(.6)
            if mux and mux.stdout and not mux.stdout.closed:
                mux.stdout.close()

    def screen(self, device):
        data = self._device(device, ["exec-out", "screencap", "-p"], timeout=12)
        if not 24 <= len(data) <= MAX_SCREEN_BYTES or data[:8] != PNG or data[12:16] != b"IHDR":
            raise PolicyError("手机没有返回有效截图；检查锁屏或应用截图限制")
        width, height = struct.unpack(">II", data[16:24])
        if not 1 <= width <= 10000 or not 1 <= height <= 10000:
            raise PolicyError("手机截图尺寸无效")
        return data

    def input(self, device, args):
        self._device(device, input_argv(args))

    def device_status_snapshot(self, device):
        """On-demand lightweight device telemetry (battery, wakefulness, lock, model). Never polled."""
        script = (
            "echo MODEL=$(getprop ro.product.model);"
            "echo RELEASE=$(getprop ro.build.version.release);"
            "echo SDK=$(getprop ro.build.version.sdk);"
            "dumpsys battery | grep -E 'level:|status:|temperature:|AC powered:|USB powered:|Wireless powered:';"
            "dumpsys power | grep -E 'mWakefulness=' | head -n 1;"
            "dumpsys window | grep -E 'mDreamingLockscreen=|isStatusBarKeyguard=' | head -n 2"
        )
        raw = self._device(device, ["shell", script], timeout=6).decode("utf-8", errors="replace")
        info = {
            "model": "", "android": "", "battery_level": None, "charging": "未知",
            "temperature_c": None, "screen": "未知", "locked": None,
            "active_screen": device.id in self.live_devices,
            "active_camera": device.id in self.camera_devices,
            "active_mic": device.id in self.mic_devices,
        }
        ac = usb = wireless = False
        b_status = None
        for line in raw.splitlines():
            s = line.strip()
            if s.startswith("MODEL="):
                info["model"] = s[6:].strip()
            elif s.startswith("RELEASE="):
                info["android"] = s[8:].strip()
            elif s.startswith("level:"):
                with suppress(ValueError):
                    info["battery_level"] = int(s.split(":", 1)[1].strip())
            elif s.startswith("status:"):
                with suppress(ValueError):
                    b_status = int(s.split(":", 1)[1].strip())
            elif s.startswith("temperature:"):
                with suppress(ValueError):
                    info["temperature_c"] = round(int(s.split(":", 1)[1].strip()) / 10.0, 1)
            elif s.startswith("AC powered:"):
                ac = s.endswith("true")
            elif s.startswith("USB powered:"):
                usb = s.endswith("true")
            elif s.startswith("Wireless powered:"):
                wireless = s.endswith("true")
            elif "mWakefulness=" in s:
                val = s.split("mWakefulness=", 1)[1].split()[0]
                info["screen"] = {
                    "Awake": "亮屏",
                    "Dozing": "息屏休眠",
                    "Asleep": "已息屏",
                    "Dreaming": "屏保中",
                }.get(val, val)
            elif "mDreamingLockscreen=true" in s or "isStatusBarKeyguard=true" in s:
                info["locked"] = True
            elif "mDreamingLockscreen=false" in s or "isStatusBarKeyguard=false" in s:
                if info["locked"] is None:
                    info["locked"] = False
        if b_status == 5:
            info["charging"] = "已充满"
        elif b_status == 2 or ac or usb or wireless:
            src = "交流电" if ac else ("USB" if usb else ("无线" if wireless else ""))
            info["charging"] = f"充电中（{src}）" if src else "充电中"
        elif b_status in (3, 4):
            info["charging"] = "未充电"
        return info
