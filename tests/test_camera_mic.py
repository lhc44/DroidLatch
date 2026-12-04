import socket
import struct
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from droidlatch.control import PhoneControl
from droidlatch.scrcpy import Scrcpy, select_camera_facing
from droidlatch.screen_mp4 import audio_fragment, init_audio, parse_aac_config, stream_audio_mp4
from droidlatch.store import PolicyError


def _parse_boxes(data):
    boxes = []
    pos = 0
    while pos + 8 <= len(data):
        size, kind = struct.unpack(">I4s", data[pos:pos + 8])
        assert size >= 8 and pos + size <= len(data)
        boxes.append((kind, data[pos + 8:pos + size]))
        pos += size
    assert pos == len(data)
    return boxes


class AudioMp4Tests(unittest.TestCase):
    def test_parse_aac_config_valid_and_invalid(self):
        # 0x1190 = AAC-LC, 48000 Hz, 2 channels
        self.assertEqual(parse_aac_config(b"\x11\x90"), (48000, 2))
        # 0x1208 = AAC-LC, 44100 Hz, 1 channel
        self.assertEqual(parse_aac_config(b"\x12\x08"), (44100, 1))
        with self.assertRaises(PolicyError):
            parse_aac_config(b"\x11")
        with self.assertRaises(PolicyError):
            parse_aac_config(b"\x17\x80")  # invalid freq index 15

    def test_init_audio_and_fragment_boxes(self):
        init = init_audio(b"\x11\x90", 48000, 2)
        top = _parse_boxes(init)
        self.assertEqual([k for k, _ in top], [b"ftyp", b"moov"])
        self.assertIn(b"mp4a", init)
        self.assertIn(b"esds", init)
        self.assertIn(b"\x11\x90", init)

        frag = audio_fragment(1, 0, [b"\x21\x11\x45", b"\x21\x11\x46\x00"])
        ftop = _parse_boxes(frag)
        self.assertEqual([k for k, _ in ftop], [b"moof", b"mdat"])
        self.assertEqual(ftop[1][1], b"\x21\x11\x45\x21\x11\x46\x00")
        moof_len = len(ftop[0][1]) + 8
        # Verify trun data_offset points exactly to mdat payload (moof_len + 8)
        trun_pos = frag.index(b"trun")
        sample_count, data_offset = struct.unpack(">Ii", frag[trun_pos + 8:trun_pos + 16])
        self.assertEqual(sample_count, 2)
        self.assertEqual(data_offset, moof_len + 8)

    def test_stream_audio_mp4_muxes_config_and_batches(self):
        left, right = socket.socketpair()
        try:
            def writer():
                try:
                    right.sendall(b"\x00aac")
                    # Config packet (bit 62 set)
                    right.sendall(struct.pack(">QI", 1 << 62, 2) + b"\x11\x90")
                    # 5 AAC frames -> first yields immediately (1 frame + init), next 4 yield as batch
                    for i in range(5):
                        frame = bytes([0x21, i, 0xAA, 0xBB])
                        right.sendall(struct.pack(">QI", 1000 + i * 21333, len(frame)) + frame)
                finally:
                    right.close()

            t = threading.Thread(target=writer, daemon=True)
            t.start()
            left.settimeout(1.0)
            chunks = list(stream_audio_mp4(left, lambda: True, batch=4))
            t.join(2)
            self.assertEqual(len(chunks), 2)
            first_boxes = _parse_boxes(chunks[0])
            self.assertEqual([k for k, _ in first_boxes], [b"ftyp", b"moov", b"moof", b"mdat"])
            second_boxes = _parse_boxes(chunks[1])
            self.assertEqual([k for k, _ in second_boxes], [b"moof", b"mdat"])
            self.assertEqual(len(second_boxes[1][1]), 16)  # 4 frames * 4 bytes
        finally:
            left.close()


class ScrcpyCameraMicTests(unittest.TestCase):
    def test_select_camera_facing(self):
        self.assertEqual(select_camera_facing("back"), "back")
        self.assertEqual(select_camera_facing("front"), "front")
        with self.assertRaises(PolicyError):
            select_camera_facing("external")

    def test_start_camera_and_mic_args(self):
        captured = []

        def fake_start(self, args, *, with_control=False, stream_attr="video", fail_msg=""):
            captured.append((list(args), with_control, stream_attr))

        with patch.object(Scrcpy, "_start_server", fake_start):
            s = Scrcpy(["adb"], {}, "/tmp/scrcpy.jar", threading.Event(), lambda: True)
            s.start_camera("front", "low")
            s.start_mic()

        cam_args, cam_ctrl, cam_attr = captured[0]
        self.assertFalse(cam_ctrl)
        self.assertEqual(cam_attr, "video")
        self.assertIn("video_source=camera", cam_args)
        self.assertIn("camera_facing=front", cam_args)
        self.assertIn("audio=false", cam_args)
        self.assertIn("control=false", cam_args)

        mic_args, mic_ctrl, mic_attr = captured[1]
        self.assertFalse(mic_ctrl)
        self.assertEqual(mic_attr, "audio")
        self.assertIn("video=false", mic_args)
        self.assertIn("audio=true", mic_args)
        self.assertIn("audio_source=mic", mic_args)
        self.assertIn("audio_codec=aac", mic_args)
        self.assertIn("control=false", mic_args)


class IndependentLeaseTests(unittest.TestCase):
    def test_screen_camera_mic_leases_are_independent(self):
        cfg = SimpleNamespace(adb="adb", adb_port=15037, adb_key="adbkey")
        ctrl = PhoneControl(cfg)
        ctrl.set_enabled(True)

        with ctrl._video_lease("dev1", "sess1", "v1") as v_lease:
            with ctrl._media_lease(
                ctrl.camera_devices, ctrl.camera_slots, "dev1", "sess1", "c1",
                active_msg="a", busy_msg="b",
            ) as c_lease:
                with ctrl._media_lease(
                    ctrl.mic_devices, ctrl.mic_slots, "dev1", "sess1", "m1",
                    active_msg="a", busy_msg="b",
                ) as m_lease:
                    # Stopping camera does not stop screen or mic
                    self.assertTrue(ctrl.camera_lease_action("dev1", "sess1", "c1", stop=True))
                    self.assertTrue(c_lease.stop.is_set())
                    self.assertFalse(v_lease.stop.is_set())
                    self.assertFalse(m_lease.stop.is_set())

                    # Stopping mic does not stop screen
                    self.assertTrue(ctrl.mic_lease_action("dev1", "sess1", "m1", stop=True))
                    self.assertTrue(m_lease.stop.is_set())
                    self.assertFalse(v_lease.stop.is_set())

                    # Blocking device stops remaining active screen lease
                    ctrl.set_blocked(["dev1"])
                    self.assertTrue(v_lease.stop.is_set())


if __name__ == "__main__":
    unittest.main()
