"""Pinned scrcpy 4.0 transport over the already authorized loopback ADB server."""
import hashlib
import logging
import os
import re
import secrets
import select
import socket
import struct
import subprocess
import threading
import time
from contextlib import suppress
from pathlib import Path

from .store import PolicyError

VERSION = "4.0"
SERVER_SHA256 = "84924bd564a1eb6089c872c7521f968058977f91f5ff02514a8c74aff3210f3a"
CLIPBOARD_LIMIT = 6000
REMOTE_CACHE = f"/data/local/tmp/droidlatch-scrcpy-cache-{VERSION}-{SERVER_SHA256}.jar"
VIDEO_PROFILES = {
    "low": (720, 20, 600_000),
    "balanced": (960, 24, 1_200_000),
    "high": (1280, 30, 2_400_000),
}
CAMERA_FACINGS = ("back", "front")
MIC_BITRATE = 64_000


def select_camera_facing(facing="back"):
    if facing not in CAMERA_FACINGS:
        raise PolicyError("不支持的摄像头方向")
    return facing


def select_video_profile(profile="balanced", kbps=""):
    if profile == "custom":
        if not re.fullmatch(r"[1-9][0-9]{1,2}", kbps) or not 10 <= int(kbps) <= 600:
            raise PolicyError("自定义码率须在 0.01 到 0.60 Mbps 之间")
        rate = int(kbps)
        if rate <= 30:
            size, fps = 256, 2
        elif rate <= 60:
            size, fps = 352, 5
        elif rate < 100:
            size, fps = 416, 8
        else:
            size, fps = (480, 12) if rate <= 200 else (576, 15) if rate <= 350 else (720, 20)
        return size, fps, rate * 1000
    if profile not in VIDEO_PROFILES or kbps:
        raise PolicyError("不支持的实时码率")
    return VIDEO_PROFILES[profile]


class LiveControlClosed(PolicyError):
    """The current screen/control lease is no longer available."""


def valid_server(path):
    if not path or not os.path.isabs(path):
        return False
    try:
        with Path(path).open("rb") as src:
            return hashlib.sha256(src.read(2_000_000)).hexdigest() == SERVER_SHA256
    except OSError:
        return False


def touch_packet(action, x, y, width, height):
    return struct.pack(">BBQIIHHHII", 2, action, 0, x, y, width, height, 0 if action == 1 else 65535, 0, 0)


def bounded_int(value, lo, hi):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,5}", value) or not lo <= int(value) <= hi:
        raise PolicyError("实时输入参数无效")
    return int(value)


def read_exact(conn, length):
    out = bytearray()
    while len(out) < length:
        block = conn.recv(length - len(out))
        if not block:
            raise ConnectionError("scrcpy 控制通道已关闭")
        out.extend(block)
    return bytes(out)


class Scrcpy:
    def __init__(self, adb, env, jar, stop, permitted):
        self.adb, self.env, self.jar = adb, env, jar
        self.stop, self.permitted = stop, permitted
        self.scid = f"{secrets.randbelow(2**31):08x}"
        self.remote = f"/data/local/tmp/droidlatch-scrcpy-{self.scid}.jar"
        self.port = None
        self.process = self.video = self.audio = self.control = None
        self.pushed = False
        self.lock = threading.Lock()

    def run(self, *args, timeout=4):
        return subprocess.run([*self.adb, *args], env=self.env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout, check=True).stdout

    def _active(self):
        return not self.stop.is_set() and self.permitted()

    def _upload(self, target):
        with subprocess.Popen([*self.adb, "push", self.jar, target], env=self.env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL) as proc:
            deadline = time.monotonic() + 22
            try:
                while proc.poll() is None:
                    if not self._active():
                        raise PolicyError("实时画面已停止")
                    if time.monotonic() >= deadline:
                        raise PolicyError("向手机传输投屏组件超时，请检查手机网络后重试")
                    self.stop.wait(.12)
                if proc.returncode:
                    raise PolicyError("手机未接收投屏组件，请检查 ADB 连接")
            finally:
                if proc.poll() is None:
                    with suppress(OSError):
                        proc.kill()

    @staticmethod
    def _remote_ok(path):
        # All paths passed here are constants or a hex session suffix generated on the host.
        return (f'[ -f {path} ] && [ ! -L {path} ] && '
                f'[ "$(toybox sha256sum {path} 2>/dev/null | cut -d " " -f 1)" = {SERVER_SHA256} ]')

    def _prepare_remote(self):
        if not self._active():
            raise PolicyError("实时画面已停止")
        probe = self.run("shell", 'toybox sha256sum /dev/null >/dev/null 2>&1 && printf hash || printf legacy', timeout=10)
        use_cache = probe.strip() == b"hash"
        self.pushed = True
        cache_ok = self._remote_ok(REMOTE_CACHE)
        per_view_ok = self._remote_ok(self.remote)
        copy = f"cp {REMOTE_CACHE} {self.remote} && chmod 0444 {self.remote}"
        if use_cache:
            # scrcpy deletes its launched path. Use a per-view copy, not the dormant cache itself.
            result = self.run("shell", f"if {cache_ok} && {copy}; then printf hit; else printf miss; fi", timeout=15)
            if result.strip() == b"hit":
                return
        self._upload(self.remote)
        if use_cache:
            pending = self.remote + ".cache-pending"
            cmd = (f"if {per_view_ok} && chmod 0444 {self.remote}; then "
                   f"(cp {self.remote} {pending} && chmod 0444 {pending} && "
                   f"{self._remote_ok(pending)} && mv -f {pending} {REMOTE_CACHE}) || rm -f {pending}; "
                   "printf verified; else printf invalid; fi")
            if self.run("shell", cmd, timeout=15).strip() != b"verified":
                raise PolicyError("手机上的投屏组件校验未通过")

    def _connect_socket(self, *, with_control=False, timeout_seconds=10):
        end = time.monotonic() + timeout_seconds
        while time.monotonic() < end and not self.stop.is_set() and self.permitted():
            if self.process.poll() is not None:
                break
            candidate = None
            try:
                candidate = socket.create_connection(("127.0.0.1", self.port), timeout=.45)
                if candidate.recv(1) != b"\x00":
                    raise ConnectionError("scrcpy 尚未就绪")
                candidate.settimeout(.5)
                if with_control:
                    self.video = candidate
                    self.control = socket.create_connection(("127.0.0.1", self.port), timeout=1.5)
                return candidate
            except OSError:
                if candidate is not None:
                    candidate.close()
                if with_control and self.video is not None:
                    self.video = None
                    raise PolicyError("scrcpy 控制通道未就绪") from None
                self.stop.wait(.12)
        return None

    def _start_server(self, args, *, with_control=False, stream_attr="video", fail_msg="手机端 scrcpy 未启动；请检查 ADB 状态或使用截图"):
        self._prepare_remote()
        result = self.run("forward", "--no-rebind", "tcp:0", f"localabstract:scrcpy_{self.scid}", timeout=8).strip()
        if not re.fullmatch(rb"[0-9]{1,5}", result) or not 1024 <= int(result) <= 65535:
            raise PolicyError("ADB 没有返回可用的本地转发端口")
        self.port = int(result)
        if self.stop.is_set() or not self.permitted():
            raise PolicyError("当前没有实时媒体权限")
        self.process = subprocess.Popen([
            *self.adb, "shell", f"CLASSPATH={self.remote}", "app_process", "/",
            "com.genymobile.scrcpy.Server", VERSION, f"scid={self.scid}",
            "tunnel_forward=true", *args,
        ], env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        conn = self._connect_socket(with_control=with_control)
        if conn is None:
            raise PolicyError(fail_msg)
        setattr(self, stream_attr, conn)

    def start(self, profile="balanced", *, kbps="", framed=False):
        size, fps, bitrate = select_video_profile(profile, kbps)
        try:
            self._start_server([
                "video_source=display", "video_codec=h264",
                *(["send_device_meta=false", "send_frame_meta=true", "send_stream_meta=true"]
                  if framed else ["raw_stream=true"]), "send_dummy_byte=true", "audio=false", "control=true",
                "clipboard_autosync=false", f"max_size={size}", f"max_fps={fps}",
                f"video_bit_rate={bitrate}", "video_codec_options=i-frame-interval=2",
                "log_level=error", "wake_up=false",
            ], with_control=True, stream_attr="video", fail_msg="手机端 scrcpy 未启动；请检查 ADB 状态或使用截图")
        except (OSError, subprocess.SubprocessError) as exc:
            logging.warning("scrcpy screen start failed: %s", type(exc).__name__)
            raise PolicyError("启动 scrcpy 失败；请检查手机连接和服务端组件") from None

    def start_camera(self, facing="back", profile="balanced", *, kbps=""):
        facing = select_camera_facing(facing)
        size, _fps, bitrate = select_video_profile(profile, kbps)
        cam_size = max(720, size)
        try:
            self._start_server([
                "video_source=camera", f"camera_facing={facing}", "video_codec=h264",
                "send_device_meta=false", "send_frame_meta=true", "send_stream_meta=true",
                "send_dummy_byte=true", "audio=false", "control=false",
                f"max_size={cam_size}", f"video_bit_rate={bitrate}",
                "video_codec_options=i-frame-interval=2", "log_level=error",
            ], with_control=False, stream_attr="video", fail_msg="手机摄像头未启动；请确认手机为 Android 12+ 且未被其他应用占用")
        except (OSError, subprocess.SubprocessError) as exc:
            logging.warning("scrcpy camera start failed: %s", type(exc).__name__)
            raise PolicyError("启动手机摄像头失败；请检查手机连接和服务端组件") from None

    def start_mic(self):
        try:
            self._start_server([
                "video=false", "audio=true", "audio_source=mic", "audio_codec=aac",
                f"audio_bit_rate={MIC_BITRATE}", "control=false",
                "send_device_meta=false", "send_frame_meta=true", "send_stream_meta=true",
                "send_dummy_byte=true", "log_level=error",
            ], with_control=False, stream_attr="audio", fail_msg="手机麦克风未启动；请确认手机为 Android 11+ 且未被其他应用占用")
        except (OSError, subprocess.SubprocessError) as exc:
            logging.warning("scrcpy mic start failed: %s", type(exc).__name__)
            raise PolicyError("启动手机麦克风失败；请检查手机连接和服务端组件") from None

    def close(self):
        for conn in (self.video, self.audio, self.control):
            if conn:
                with suppress(OSError):
                    conn.shutdown(socket.SHUT_RDWR)
                conn.close()
        if self.process and self.process.poll() is None:
            # Closing the sockets lets scrcpy terminate normally and restore device state.
            try:
                self.process.wait(timeout=.45)
            except subprocess.TimeoutExpired:
                with suppress(OSError, subprocess.SubprocessError):
                    self.process.kill()
                    self.process.wait(timeout=.5)
        if self.port is not None:
            with suppress(OSError, subprocess.SubprocessError):
                self.run("forward", "--remove", f"tcp:{self.port}", timeout=3)
        if self.pushed:
            with suppress(OSError, subprocess.SubprocessError):
                self.run("shell", "rm", "-f", self.remote, self.remote + ".cache-pending", timeout=3)

    def apply(self, operation, args):
        if not self.lock.acquire(False):
            raise PolicyError("上一条实时操作尚未完成")
        try:
            if not self.control or self.stop.is_set() or not self.permitted():
                raise LiveControlClosed("实时画面还未就绪或已关闭")
            if operation == "clipboard-read":
                self.control.sendall(b"\x08\x00")
                if not select.select([self.control], [], [], 1.2)[0]:
                    return {"text": ""}
                if read_exact(self.control, 1) != b"\x00":
                    raise PolicyError("手机没有返回剪贴板文字")
                length, = struct.unpack(">I", read_exact(self.control, 4))
                if length > CLIPBOARD_LIMIT:
                    # Consume a bounded upstream clipboard message so it cannot be misread on the next action.
                    if length > 262144:
                        self.stop.set()
                    else:
                        read_exact(self.control, length)
                    raise PolicyError("手机剪贴板文字超过 6000 字节")
                return {"text": read_exact(self.control, length).decode("utf-8", errors="replace")}
            if operation == "clipboard-write":
                raw = args.get("text", "").encode("utf-8")
                if not raw or len(raw) > CLIPBOARD_LIMIT:
                    raise PolicyError("请输入不超过 6000 字节 的文字")
                self.control.sendall(struct.pack(">BQBI", 9, 0, 1, len(raw)) + raw)
                return {"ok": True}
            if operation not in {"live-tap", "live-swipe"}:
                raise PolicyError("未知实时操作")
            w = bounded_int(args.get("width"), 1, 4096)
            h = bounded_int(args.get("height"), 1, 4096)
            x = bounded_int(args.get("x"), 0, w - 1)
            y = bounded_int(args.get("y"), 0, h - 1)
            points = [(x, y)]
            if operation == "live-swipe":
                x2 = bounded_int(args.get("x2"), 0, w - 1)
                y2 = bounded_int(args.get("y2"), 0, h - 1)
                duration = bounded_int(args.get("duration"), 80, 600)
                total = max(4, min(12, duration // 32))
                points += [(round(x + (x2-x)*i/total), round(y + (y2-y)*i/total)) for i in range(1, total+1)]
            conn = self.control
            conn.sendall(touch_packet(0, x, y, w, h))
            last = (x, y)
            try:
                for nx, ny in points[1:]:
                    if self.stop.wait(duration / 1000 / (len(points)-1)) or not self.permitted():
                        break
                    conn.sendall(touch_packet(2, nx, ny, w, h))
                    last = (nx, ny)
            finally:
                with suppress(OSError):
                    conn.sendall(touch_packet(1, *last, w, h))
            return {"ok": True}
        except socket.timeout:
            # No following command may consume a partial response from this session.
            self.stop.set()
            raise LiveControlClosed("手机没有及时响应，请重新打开实时画面") from None
        except OSError:
            self.stop.set()
            raise LiveControlClosed("实时控制连接已结束") from None
        finally:
            self.lock.release()
