
from pathlib import Path
import os
import shutil
import subprocess
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
import unittest

from droidlatch.control import PhoneControl
from droidlatch.store import PolicyError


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

    def test_bounded_muted_screen_from_synthetic_h264_and_cleanup(self):
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("FFmpeg is needed for the synthetic (no-phone) stream")
        proc = []
        calls = []
        def popen(argv, **kwargs):
            calls.append(argv)
            if argv[0] == "fake-adb":
                self.assertIn("screenrecord", argv)
                self.assertNotIn("audio", " ".join(argv))
                argv = [ffmpeg, "-loglevel", "error", "-re", "-f", "lavfi", "-i",
                        "testsrc2=size=160x240:rate=15", "-t", "6", "-c:v", "libx264",
                        "-preset", "ultrafast", "-tune", "zerolatency", "-f", "h264", "pipe:1"]
            child = subprocess.Popen(argv, **kwargs)
            proc.append(child)
            return child

        phone = self.make_control(popen)
        phone.ffmpeg = ffmpeg
        phone.set_enabled(True)
        permitted = True
        device = SimpleNamespace(id="test", port=15555)
        with patch.object(phone, "_device") as check:
            with phone.video(device, lambda: permitted) as frames:
                first = b""
                for _ in range(32):
                    first += next(frames)
                    if b"\xff\xd8" in first:
                        break
                self.assertIn(b"--droidlatch-screen", first)
                self.assertIn(b"image/jpeg", first.lower())
                self.assertIn(b"\xff\xd8", first)
                self.assertIn("-an", calls[1])
                # Simulate a disconnected browser with no periodic renewal, even if a proxy holds its socket.
                phone.live_devices["test"].expires = time.monotonic() - 0.1
                self.assertIsNone(next(frames, None))
            check.assert_called_once_with(device, ["get-state"])
        self.assertTrue(all(p.poll() is not None for p in proc))
        self.assertFalse(phone.children)
        self.assertFalse(phone.live_devices)
