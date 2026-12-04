
from pathlib import Path
import os
import shutil
import socket
import subprocess
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
import unittest

from droidlatch.control import PhoneControl
from droidlatch.store import PolicyError
from droidlatch.scrcpy import Scrcpy, REMOTE_CACHE, select_video_profile


class LiveVideoTests(unittest.TestCase):
    def make_control(self, popen=subprocess.Popen):
        return PhoneControl(SimpleNamespace(adb="fake-adb", adb_port=15037, adb_key=Path("test")), popen=popen)

    def test_disabled_without_ffmpeg(self):
        phone = self.make_control()
        phone.ffmpeg = ""
        with self.assertRaises(PolicyError), phone.video(SimpleNamespace(id="test", port=15555), lambda: True):
            self.fail("Video opened without FFmpeg")

    def test_same_session_refresh_releases_first_and_stale_stop_is_ignored(self):
        phone = self.make_control()
        started, released = threading.Event(), threading.Event()
        failures = []

        def previous():
            try:
                with phone._video_lease("test", "admin-a", "old-view") as lease:
                    started.set()
                    if not lease.stop.wait(1.5):
                        raise AssertionError("refresh did not stop previous lease")
                released.set()
            except BaseException as error:
                failures.append(error)

        t = threading.Thread(target=previous)
        t.start()
        try:
            self.assertTrue(started.wait(1))
            with self.assertRaises(PolicyError), phone._video_lease("test", "admin-b", "other-view"):
                self.fail("another session took over a live stream")
            with phone._video_lease("test", "admin-a", "new-view") as lease:
                self.assertTrue(released.wait(.5))
                self.assertFalse(phone.video_lease_action("test", "admin-a", "old-view", stop=True))
                self.assertFalse(lease.stop.is_set())
                self.assertTrue(phone.video_lease_action("test", "admin-a", "new-view"))
                self.assertTrue(phone.video_lease_action("test", "admin-a", "new-view", stop=True))
                self.assertTrue(lease.stop.is_set())
        finally:
            t.join(2)
        self.assertFalse(failures)
        self.assertFalse(phone.live_devices)

    def test_verified_cache_hit_avoids_upload(self):
        link = Scrcpy(["adb"], {}, "server.jar", threading.Event(), lambda: True)
        with patch.object(link, "run", side_effect=[b"hash", b"hit"]) as run, patch.object(link, "_upload") as upload:
            link._prepare_remote()
        upload.assert_not_called()
        self.assertIn(REMOTE_CACHE, run.call_args.args[1])
        self.assertIn(link.remote, run.call_args.args[1])
        self.assertNotEqual(link.remote, REMOTE_CACHE)

    def test_cold_component_is_verified_before_use(self):
        link = Scrcpy(["adb"], {}, "server.jar", threading.Event(), lambda: True)
        with patch.object(link, "run", side_effect=[b"hash", b"miss", b"invalid"]), patch.object(link, "_upload") as upload:
            with self.assertRaises(PolicyError):
                link._prepare_remote()
        upload.assert_called_once_with(link.remote)

    def test_stale_device_state_reconnects_specific_transport_once(self):
        control = self.make_control()
        device = SimpleNamespace(id="test", port=15555)
        with patch.object(control, "_state", side_effect=[b"device", None, b"device"]), patch.object(
            control, "_run", side_effect=[PolicyError("stale"), (0, b""), (0, b""), (0, b"droidlatch-ready")]
        ) as run:
            control._preview_ready(device, lambda: True)
        self.assertEqual(run.call_args_list[1].args[1], ["disconnect", "127.0.0.1:15555"])
        self.assertEqual(run.call_args_list[2].args[1], ["connect", "127.0.0.1:15555"])

    def test_custom_bitrate_bounds_and_resolution(self):
        self.assertEqual(select_video_profile("custom", "10"), (256, 2, 10_000))
        self.assertEqual(select_video_profile("custom", "60"), (352, 5, 60_000))
        self.assertEqual(select_video_profile("custom", "100"), (480, 12, 100_000))
        self.assertEqual(select_video_profile("custom", "300"), (576, 15, 300_000))
        self.assertEqual(select_video_profile("custom", "600"), (720, 20, 600_000))
        for value in ("", "9", "09", "601", "100000", "1e2", "300.0"):
            with self.assertRaises(PolicyError):
                select_video_profile("custom", value)

    def test_bounded_muted_screen_from_synthetic_h264_and_cleanup(self):
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("FFmpeg is needed for the synthetic (no-phone) stream")
        proc = []
        control = self.make_control()
        control.direct_video = False
        control.ffmpeg = ffmpeg
        control.video_available = True
        control.set_enabled(True)

        class FakeScrcpy:
            def __init__(self, adb, env, jar, stop, permitted):
                self.video, self.feeder = socket.socketpair()
                self.stop = stop
                self.video.settimeout(.3)
                self.process = None

            def start(self, profile, *, kbps=""):
                assert profile in ("low", "balanced", "high")
                self.process = subprocess.Popen([ffmpeg, "-loglevel", "error", "-re", "-f", "lavfi", "-i",
                    "testsrc2=size=160x240:rate=20", "-t", "6", "-c:v", "libx264", "-g", "10",
                    "-preset", "ultrafast", "-tune", "zerolatency", "-f", "h264", "pipe:1"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                proc.append(self.process)
                def feed():
                    try:
                        count = 0
                        while data := self.process.stdout.read1(8192):
                            self.feeder.sendall(data)
                            count += 1
                            if count == 12:
                                self.stop.wait(1.1)
                    except OSError:
                        pass
                    finally:
                        self.feeder.close()
                self.thread = threading.Thread(target=feed, daemon=True)
                self.thread.start()

            def close(self):
                self.video.close()
                if self.process:
                    self.process.kill()
                    self.process.wait(2)
                    self.thread.join(2)
                    self.process.stdout.close()

        device = SimpleNamespace(id="test", port=15555)
        with patch("droidlatch.control.Scrcpy", FakeScrcpy), patch.object(control, "_preview_ready") as check:
            with control.video(device, lambda: True) as frames:
                first = b""
                for _ in range(64):
                    first += next(frames)
                    if b"moof" in first and b"mdat" in first:
                        break
                for box in (b"ftyp", b"moov", b"avcC", b"moof", b"mdat"):
                    self.assertIn(box, first)
                if ffprobe := shutil.which("ffprobe"):
                    while first.count(b"moof") < 24:
                        first += next(frames)
                    raw = subprocess.check_output([ffprobe, "-v", "error", "-show_entries",
                                                   "packet=pts_time", "-of", "csv=p=0", "-i", "pipe:0"], input=first)
                    pts = [float(v) for v in raw.decode().splitlines() if v and v != "N/A"]
                    self.assertGreaterEqual(len(pts), 22)
                    self.assertTrue(all(.040 < b - a < .044 for a, b in zip(pts, pts[1:])), pts)
                control.live_devices["test"].expires = time.monotonic() - 0.1
                self.assertIsNone(next(frames, None))
            self.assertEqual(check.call_args.args[0], device)
            self.assertTrue(callable(check.call_args.args[1]))
        self.assertTrue(all(child.poll() is not None for child in proc))
        self.assertFalse(control.children)
        self.assertFalse(control.live_devices)
