"""Android adbkey.pub parsing and stable fingerprints of the canonical RSA public key."""
import base64
import binascii
import hashlib
import struct

from .store import PolicyError


ADB_KEY = struct.Struct("<II256s256sI")


def fingerprint(key):
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    data = key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return "ADB-SHA256:" + base64.b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")


def android_key(key):
    numbers = key.public_numbers()
    n, e = numbers.n, numbers.e
    if key.key_size != 2048 or e not in (3, 65537):
        raise ValueError("Expected a 2048-bit Android ADB RSA key")
    n0inv = -pow(n, -1, 1 << 32) % (1 << 32)
    rr = pow(2, 4096, n)
    return base64.b64encode(ADB_KEY.pack(64, n0inv, n.to_bytes(256, "little"),
                                         rr.to_bytes(256, "little"), e)).decode()


def adb_public_key(text):
    from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicNumbers
    try:
        text = text.strip()
        if not 1 <= len(text) <= 2048 or any(ch in text for ch in "\r\n\0"):
            raise ValueError()
        wire = text.split()[0]
        words, _, modulus, _, exponent = ADB_KEY.unpack(base64.b64decode(wire, validate=True))
        n = int.from_bytes(modulus, "little")
        if words != 64 or n.bit_length() != 2048 or n % 2 == 0 or exponent not in (3, 65537):
            raise ValueError()
        key = RSAPublicNumbers(exponent, n).public_key()
        return android_key(key), fingerprint(key)
    except (ValueError, IndexError, struct.error, binascii.Error):
        raise PolicyError("请粘贴官方 ADB 的 adbkey.pub 公钥，不要粘贴私钥") from None
