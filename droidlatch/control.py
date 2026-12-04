"""Admin-only screen and bounded input via a separate loopback ADB server."""
import os
import struct
import subprocess
import threading

from .store import PolicyError


PNG = b"\x89PNG\r\n\x1a\n"
MAX_SCREEN_BYTES = 18 * 1024 * 1024
KEYS = {"back": "KEYCODE_BACK", "home": "KEYCODE_HOME", "wake": "KEYCODE_WAKEUP"}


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
        self.children = set()

    def set_enabled(self, enabled):
        with self.lock:
            self.enabled = bool(enabled)
            if not self.enabled:
                for child in self.children:
                    try:
                        child.kill()
                    except OSError:
                        pass

    def _run(self, argv, timeout=5):
        with self.lock:
            if not self.enabled:
                raise PolicyError("手机控制已关闭")
            try:
                p = self.popen(self.base + argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, env=self.env)
            except OSError:
                raise PolicyError("服务器 ADB 未配置或无法启动") from None
            self.children.add(p)
        try:
            out, _ = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()
            raise PolicyError("手机没有响应；请检查网络或调试授权") from None
        finally:
            with self.lock:
                self.children.discard(p)
        return p.returncode, out

    def _device(self, device, cmd):
        if not self.slots.acquire(False):
            raise PolicyError("手机控制正忙，请稍后重试")
        address = f"127.0.0.1:{device.port}"
        serial = ["-s", address]
        try:
            code, state = self._run(serial + ["get-state"])
            if code or state.strip() != b"device":
                self._run(["connect", address])
                code, state = self._run(serial + ["get-state"])
                if code or state.strip() != b"device":
                    raise PolicyError("ADB 未就绪；检查手机在线状态以及服务器 ADB 密钥是否已获准")
            code, output = self._run(serial + cmd)
            if code:
                raise PolicyError("操作没有完成；请刷新手机状态")
            return output
        finally:
            self.slots.release()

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
