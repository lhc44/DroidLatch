"""Bounded scrcpy v4 H.264 packets to browser fMP4, one fragment per access unit."""
import re
import socket
import struct
import time

from .store import PolicyError

_TIMESCALE = 90_000
_MATRIX = struct.pack(">9I", 65536, 0, 0, 0, 65536, 0, 0, 0, 1 << 30)
_ANNEX_B = re.compile(rb"\x00\x00\x00?\x01")
_MAX_PACKET = 2 * 1024 * 1024


def pack(spec, *values):
    return struct.pack(">" + spec, *values)


def box(kind, payload):
    return pack("I4s", len(payload) + 8, kind) + payload


def full(kind, payload, *, flags=0, version=0):
    return box(kind, pack("I", (version << 24) | flags) + payload)


def init_video(width, height, sps, pps):
    avcc = bytes((1, *sps[1:4], 255, 225)) + pack("H", len(sps)) + sps + b"\x01" + pack("H", len(pps)) + pps
    visual = (b"\x00"*6 + pack("H", 1) + b"\x00"*16 + pack("HHII", width, height, 72 << 16, 72 << 16)
              + b"\x00"*4 + pack("H", 1) + b"\x00"*32 + pack("HH", 24, 65535))
    sample = box(b"avc1", visual + box(b"avcC", avcc))
    stbl = box(b"stbl", full(b"stsd", pack("I", 1) + sample)
               + full(b"stts", bytes(4)) + full(b"stsc", bytes(4))
               + full(b"stsz", bytes(8)) + full(b"stco", bytes(4)))
    dinf = box(b"dinf", full(b"dref", pack("I", 1) + full(b"url ", b"", flags=1)))
    minf = box(b"minf", full(b"vmhd", bytes(8), flags=1) + dinf + stbl)
    mdia = box(b"mdia", full(b"mdhd", pack("IIIIHH", 0, 0, _TIMESCALE, 0, 0x55C4, 0))
               + full(b"hdlr", pack("I4s", 0, b"vide") + bytes(12) + b"VideoHandler\x00") + minf)
    tkhd = full(b"tkhd", pack("IIIII", 0, 0, 1, 0, 0) + bytes(16) + _MATRIX
                + pack("II", width << 16, height << 16), flags=7)
    mvhd = full(b"mvhd", pack("IIIIIH", 0, 0, 1000, 0, 65536, 256)
                + bytes(10) + _MATRIX + bytes(24) + pack("I", 2))
    mvex = box(b"mvex", full(b"trex", pack("IIIII", 1, 1, 0, 0, 0)))
    return box(b"ftyp", b"iso6\x00\x00\x00\x01iso6isomavc1mp41") + box(
        b"moov", mvhd + box(b"trak", tkhd + mdia) + mvex
    )


def fragment(sequence, timestamp, duration, sample, key):
    sample_flags = 0x02000000 if key else 0x01010000
    mfhd = full(b"mfhd", pack("I", sequence))
    traf = full(b"tfhd", pack("I", 1), flags=0x020000) + full(b"tfdt", pack("Q", timestamp), version=1)
    offset = 8 + len(mfhd) + 8 + len(traf) + 32 + 8
    trun = full(b"trun", pack("IiIII", 1, offset, duration, len(sample), sample_flags), flags=0x0701)
    return box(b"moof", mfhd + box(b"traf", traf + trun)) + box(b"mdat", sample)


def stream_mp4(conn, fps, allowed):
    """No lookahead: send the current picture as soon as its complete packet arrives."""
    deadline = time.monotonic() + 8
    sequence = 0
    dimensions = None
    sps = pps = config = None
    length = max(1, round(_TIMESCALE / fps))

    def exact(count):
        data = bytearray()
        while len(data) < count:
            if not allowed():
                raise EOFError
            if not sequence and time.monotonic() >= deadline:
                raise PolicyError("手机没有返回第一帧实时画面")
            try:
                more = conn.recv(min(count - len(data), 65536))
            except socket.timeout:
                continue
            if not more:
                raise EOFError
            data.extend(more)
        return bytes(data)

    try:
        if exact(4) != b"h264":
            raise PolicyError("手机没有返回 H.264 画面")
        while allowed():
            flags, count = struct.unpack(">QI", exact(12))
            if flags & (1 << 63):
                size = (flags & 0xffffffff, count)
                if not all(16 <= n <= 4096 for n in size):
                    raise PolicyError("手机视频尺寸无效")
                if size != dimensions:
                    dimensions, sps, pps, config = size, None, None, None
                continue
            if not 0 < count <= _MAX_PACKET:
                raise PolicyError("手机视频分片尺寸无效")
            payload = exact(count)
            units = _ANNEX_B.split(payload)
            if len(units) < 2 or units[0].strip(b"\x00"):
                raise PolicyError("手机视频编码格式不兼容")
            sample = bytearray()
            contains_picture = False
            key = bool(flags & (1 << 61))
            for unit in units[1:]:
                if not unit:
                    continue
                opcode = unit[0] & 31
                if opcode == 7:
                    sps = unit
                elif opcode == 8:
                    pps = unit
                else:
                    key |= opcode == 5
                    contains_picture |= 1 <= opcode <= 5
                    sample += pack("I", len(unit)) + unit
            if not contains_picture or not dimensions or not sps or not pps or len(sps) < 4:
                continue
            new_config = (dimensions, sps, pps)
            header = b""
            if config != new_config:
                if not key or len(sps) > 65535 or len(pps) > 65535:
                    continue
                config = new_config
                header = init_video(*dimensions, sps, pps)
            timestamp = sequence * length
            sequence += 1
            yield header + fragment(sequence, timestamp, length, sample, key)
    except (EOFError, OSError):
        return
    except PolicyError:
        if not sequence:
            raise
