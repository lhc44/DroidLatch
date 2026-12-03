"""Single-process, loopback-only TCP gateway with actively revocable streams."""
from dataclasses import dataclass, field
import contextlib
import os
import select
import socket
import tempfile
import threading


def close_socket(sock):
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)
    with contextlib.suppress(OSError):
        sock.close()


def publish_keys(path, rows):
    # One fingerprint may be approved for more than one phone.
    by_fp = {}
    for r in rows:
        entry = by_fp.setdefault(r["fingerprint"], (r["public_key"], []))
        entry[1].append(r["port"])
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".droidlatch-keys-", dir=path.parent)
    try:
        os.chmod(tmp, 0o640)
        with os.fdopen(fd, "w", encoding="ascii", newline="\n") as f:
            for fp, (key, ports) in sorted(by_fp.items()):
                destinations = ",".join(f'permitopen="127.0.0.1:{p}"' for p in sorted(ports))
                f.write(f"{fp}\t restrict,port-forwarding,{destinations} {key}\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)


def get_key_lines(path, fingerprint):
    # Never print unstructured extra text into sshd.
    import re
    if not re.fullmatch(r"SHA256:[A-Za-z0-9+/]{43}", fingerprint):
        return []
    try:
        with open(path, encoding="ascii") as f:
            return [line.strip() for row in f
                    for fp, sep, line in [row.partition("\t")] if sep and fp == fingerprint]
    except OSError:
        return []


@dataclass
class Lane:
    port: int
    target: int
    sock: socket.socket
    streams: dict = field(default_factory=dict)


class Gateway:
    def __init__(self, limit=48):
        self.lock = threading.RLock()
        self.lanes = {}
        self.errors = {}
        self.limit = limit
        self.active = 0

    def _remove(self, ident):
        lane = self.lanes.pop(ident)
        close_socket(lane.sock)
        for stream in list(lane.streams.values()):
            for sock in stream:
                close_socket(sock)

    def replace(self, wanted):
        """Apply policy; returns only successfully listening grant IDs."""
        with self.lock:
            for ident, lane in list(self.lanes.items()):
                if wanted.get(ident) != (lane.port, lane.target):
                    self._remove(ident)
            self.errors = {}
            for ident, (port, target) in wanted.items():
                if ident in self.lanes:
                    continue
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                try:
                    if os.name == "nt":
                        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                    else:
                        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    sock.bind(("127.0.0.1", port))
                    sock.listen(8)
                    sock.settimeout(0.5)
                    lane = self.lanes[ident] = Lane(port, target, sock)
                    threading.Thread(target=self._accept, args=(ident, lane), daemon=True).start()
                except OSError as error:
                    close_socket(sock)
                    self.errors[ident] = error.errno
            return set(self.lanes)

    def _accept(self, ident, lane):
        while True:
            try:
                visitor, peer = lane.sock.accept()
            except TimeoutError:
                with self.lock:
                    if self.lanes.get(ident) is not lane:
                        return
                continue
            except OSError:
                return
            with self.lock:
                if (self.lanes.get(ident) is not lane or peer[0] != "127.0.0.1"
                        or self.active >= self.limit or len(lane.streams) >= 6):
                    close_socket(visitor)
                    continue
                upstream = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sid = object()
                lane.streams[sid] = (visitor, upstream)
                self.active += 1
                threading.Thread(target=self._pipe, args=(lane, sid, visitor, upstream), daemon=True).start()

    def _pipe(self, lane, sid, left, right):
        try:
            right.settimeout(4)
            right.connect(("127.0.0.1", lane.target))
            left.settimeout(4)
            readable = [left, right]
            other = {left: right, right: left}
            while readable:
                ready, _, errors = select.select(readable, [], readable, 2)
                if errors:
                    break
                for src in ready:
                    chunk = src.recv(65536)
                    if not chunk:
                        readable.remove(src)
                        with contextlib.suppress(OSError):
                            other[src].shutdown(socket.SHUT_WR)
                    else:
                        other[src].sendall(chunk)
        except (OSError, ValueError):
            pass  # Includes active revocation and transport shutdown.
        finally:
            close_socket(left)
            close_socket(right)
            with self.lock:
                lane.streams.pop(sid, None)
                self.active -= 1

    def snapshot(self):
        with self.lock:
            return {str(ident): len(lane.streams) for ident, lane in self.lanes.items()}, dict(self.errors)

    def close(self):
        self.replace({})
