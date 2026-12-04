"""Admin-only screen and bounded input via a separate loopback ADB server."""
from contextlib import contextmanager
from dataclasses import dataclass, field
import os
import queue
import re
import struct
import subprocess
import threading
import time

from .store import PolicyError


PNG = b"\x89PNG\r\n\x1a\n"
MAX_SCREEN_BYTES = 18 * 1024 * 1024
KEYS = {"back": "KEYCODE_BACK", "home": "KEYCODE_HOME", "wake": "KEYCODE_WAKEUP"}

VIEW_IDLE_SECONDS = 12

@dataclass
class VideoLease:
    owner: str
    view: str
    expires: float = field(default_factory=lambda: time.monotonic() + VIEW_IDLE_SECONDS)
    stop: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)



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
        self.live_devices = {}
        self.live_slots = threading.BoundedSemaphore(2)
        self.ffmpeg = os.environ.get("DROIDLATCH_FFMPEG", "")

    def set_enabled(self, enabled):
        with self.lock:
            self.enabled = bool(enabled)
            self._stop_blocked()

    def set_blocked(self, devices):
        with self.lock:
            self.blocked = frozenset(devices)
            self._stop_blocked()

    def _stop_blocked(self):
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

    def _device(self, device, cmd):
        address = f"127.0.0.1:{device.port}"
        serial = ["-s", address]
        with self._operation(device.id):
            state = self._state(device.id, address)
            if state is None or state == b"offline":
                self._run(device.id, ["connect", address])
                state = self._state(device.id, address)
            self._require_ready(device, state)
            code, output = self._run(device.id, serial + cmd)
            if code:
                raise PolicyError("操作没有完成；请刷新手机状态")
            return output

    def video_lease_action(self, ident, owner, view, *, stop=False):
        with self.lock:
            lease = self.live_devices.get(ident)
            if (not lease or lease.owner != owner or lease.view != view or
                    lease.stop.is_set() or time.monotonic() >= lease.expires):
                return False
            if stop:
                lease.stop.set()
            else:
                lease.expires = time.monotonic() + VIEW_IDLE_SECONDS
            return True

    @contextmanager
    def _video_lease(self, ident, owner, view):
        with self.lock:
            current = self.live_devices.get(ident)
            if current:
                if current.owner != owner:
                    raise PolicyError("这台手机已有实时画面")
                # Refresh by the same session retires the old capture before allocating the new one.
                current.stop.set()
        if current and not current.done.wait(2):
            raise PolicyError("旧画面正在释放，请稍后重试")
        with self.lock:
            if ident in self.live_devices or not self.live_slots.acquire(False):
                raise PolicyError("实时画面正忙")
            lease = VideoLease(owner, view)
            self.live_devices[ident] = lease
        try:
            yield lease
        finally:
            with self.lock:
                self.live_devices.pop(ident, None)
                self.live_slots.release()
                lease.done.set()

    @contextmanager
    def video(self, device, permitted, *, owner="", view=""):
        """A bounded, silent screen stream; no screen or audio files on either host."""
        if not self.ffmpeg or not os.path.isabs(self.ffmpeg):
            raise PolicyError("此服务器未配置实时画面")
        with self._video_lease(device.id, owner, view) as lease:
            with self._video_capture(device, permitted, lease) as stream:
                yield stream

    @contextmanager
    def _video_capture(self, device, permitted, lease):
        ident = device.id
        children = []
        stop = lease.stop
        reader = None
        try:
            # Select and authorize only the registered loopback device, as for screenshots.
            self._device(device, ["get-state"])
            with self.lock:
                if not self.enabled or ident in self.blocked or stop.is_set() or not permitted():
                    raise PolicyError("当前没有实时画面权限")
                adb = self.popen(self.base + ["-s", f"127.0.0.1:{device.port}", "exec-out",
                            "screenrecord", "--output-format=h264", "--bit-rate", "3000000",
                            "--time-limit", "120", "-"], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=self.env)
                self.children[adb] = ident
                children.append(adb)
                try:
                    ffmpeg = self.popen([self.ffmpeg, "-hide_banner", "-loglevel", "error",
                                        "-probesize", "32768", "-analyzeduration", "0",
                                        "-f", "h264", "-i", "pipe:0", "-an",
                                        "-vf", "fps=12,scale=trunc(min(720\\,iw)/2)*2:-2",
                                        "-q:v", "6", "-threads", "1", "-f", "mpjpeg",
                                        "-boundary_tag", "droidlatch-screen", "pipe:1"],
                                        stdin=adb.stdout, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                finally:
                    adb.stdout.close()
                self.children[ffmpeg] = ident
                children.append(ffmpeg)
            chunks = queue.Queue(maxsize=6)

            def read_output():
                try:
                    while not stop.is_set():
                        block = ffmpeg.stdout.read1(16384)
                        if not block:
                            break
                        while not stop.is_set():
                            try:
                                chunks.put(block, timeout=.25)
                                break
                            except queue.Full:
                                continue
                except (OSError, ValueError):
                    pass

            reader = threading.Thread(target=read_output, daemon=True)
            reader.start()

            def body():
                deadline = time.monotonic() + 120
                last = time.monotonic()
                while not stop.is_set() and time.monotonic() < min(lease.expires, deadline) and permitted():
                    try:
                        block = chunks.get(timeout=.5)
                    except queue.Empty:
                        if not reader.is_alive() or time.monotonic() - last > 8:
                            return
                        continue
                    last = time.monotonic()
                    yield block

            yield body()
        except OSError:
            raise PolicyError("无法启动实时画面；请检查 ADB 和 FFmpeg") from None
        finally:
            stop.set()
            with self.lock:
                for child in children:
                    try:
                        child.kill()
                    except OSError:
                        pass
                    self.children.pop(child, None)
            for child in children:
                try:
                    child.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
            if reader is not None:
                reader.join(.5)
            for child in children:
                if child.stdout and not child.stdout.closed:
                    child.stdout.close()

    def screen(self, device):
        data = self._device(device, ["exec-out", "screencap", "-p"])
        if not 24 <= len(data) <= MAX_SCREEN_BYTES or data[:8] != PNG or data[12:16] != b"IHDR":
            raise PolicyError("手机没有返回有效截图；检查锁屏或应用截图限制")
        width, height = struct.unpack(">II", data[16:24])
        if not 1 <= width <= 10000 or not 1 <= height <= 10000:
            raise PolicyError("手机截图尺寸无效")
        return data

    def input(self, device, args):
        self._device(device, input_argv(args))
