import io
import shutil
import struct
import subprocess
import unittest

from droidlatch.screen_mp4 import stream_mp4


class PacketMux(unittest.TestCase):
    def test_last_frame_does_not_wait_for_another_packet(self):
        ffmpeg = shutil.which("ffmpeg")
        ffprobe = shutil.which("ffprobe")
        if not ffmpeg or not ffprobe:
            self.skipTest("FFmpeg and ffprobe required")
        raw = subprocess.check_output([
            ffmpeg, "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=160x240:rate=10",
            "-frames:v", "2", "-c:v", "libx264", "-g", "1", "-x264-params", "aud=1",
            "-f", "h264", "pipe:1",
        ])
        import re
        images = list(re.finditer(rb"\x00\x00\x00?\x01\x09", raw))
        self.assertEqual(len(images), 2)
        config = b"h264" + struct.pack(">III", 1 << 31, 160, 240)
        a, b = raw[:images[1].start()], raw[images[1].start():]

        class Stream:
            def __init__(self):
                self.pending = io.BytesIO(config + struct.pack(">QI", (1 << 61) + 100, len(a)) + a)

            def recv(self, count):
                data = self.pending.read(count)
                if not data:
                    raise AssertionError("Attempted to look ahead beyond supplied frame")
                return data

        s = Stream()
        mp4 = stream_mp4(s, 10, lambda: True)
        first = next(mp4)
        self.assertIn(b"moof", first)
        s.pending = io.BytesIO(struct.pack(">QI", (1 << 61) + 99999999, len(b)) + b)
        second = next(mp4)
        self.assertIn(b"moof", second)
        self.assertNotIn(b"avcC", second)
        result = subprocess.check_output([
            ffprobe, "-v", "error", "-show_entries", "packet=pts_time",
            "-of", "csv=p=0", "pipe:0",
        ], input=first + second)
        self.assertEqual([float(x) for x in result.splitlines()], [0.0, 0.1])
        subprocess.run([ffmpeg, "-v", "error", "-i", "pipe:0", "-f", "null", "-"],
                       input=first + second, check=True)
