"""Real isolated OpenSSH smoke test. For Linux CI; no existing sshd is modified."""
from contextlib import ExitStack, suppress
from pathlib import Path
import grp
import os
import pwd
import shutil
import socket
import socketserver
import subprocess
import tempfile
import time

from droidlatch.config import Config, Device
from droidlatch.service import Service, password_hash
from tests.test_droidlatch import Echo, free_span, worker


def free():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def conn(port):
    return socket.create_connection(("127.0.0.1", port), timeout=2)


def wait_open(port, process):
    for _ in range(80):
        try:
            with conn(port):
                return
        except OSError:
            if process.poll() is not None:
                raise RuntimeError(f"Process exited early ({process.returncode})")
            time.sleep(0.05)
    raise RuntimeError(f"Listening port {port} did not open")


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)


def run():
    if os.geteuid() != 0 or not os.getenv("SUDO_USER"):
        raise RuntimeError("Use sudo from a non-root user, on a disposable Linux runner")
    operator = pwd.getpwnam(os.environ["SUDO_USER"]).pw_name
    sshd = shutil.which("sshd") or "/usr/sbin/sshd"
    # OpenSSH expects a privilege-separation directory even for its private fixture.
    Path("/run/sshd").mkdir(mode=0o755, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="droidlatch-ssh-", dir="/run") as td, ExitStack() as stack:
        root = Path(td)
        root.chmod(0o755)
        policy = root / "policy"
        policy.mkdir()
        gid = grp.getgrnam("nogroup").gr_gid
        os.chown(policy, 0, gid)
        policy.chmod(0o2750)
        source = root / "source"
        shutil.copytree(Path(__file__).resolve().parents[1] / "droidlatch", source / "droidlatch",
                        ignore=shutil.ignore_patterns("__pycache__"))
        keys = policy / "authorized.map"
        helper = root / "authorized"
        helper.write_text(f'#!/bin/sh\nPYTHONPATH="{source}" exec /usr/bin/python3 -m droidlatch ssh-keys '
                          f'--file "{keys}" --fingerprint "$1"\n')
        helper.chmod(0o755)
        approved = []
        for name in ("host", "alice", "bob"):
            file = root / name
            subprocess.run(["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(file)],
                           check=True, capture_output=True)
        port = free()
        known = root / "known"
        pub = (root / "host.pub").read_text().split()[:2]
        known.write_text(f"[127.0.0.1]:{port} {' '.join(pub)}\n")
        cfg = root / "sshd.conf"
        cfg.write_text(f"""Port {port}
ListenAddress 127.0.0.1
HostKey {root / 'host'}
PidFile {root / 'sshd.pid'}
UsePAM yes
AllowUsers {operator}
PermitRootLogin no
AuthenticationMethods publickey
PasswordAuthentication no
KbdInteractiveAuthentication no
AuthorizedKeysFile none
AuthorizedKeysCommand {helper} %f
AuthorizedKeysCommandUser nobody
AllowTcpForwarding local
AllowStreamLocalForwarding no
GatewayPorts no
MaxSessions 0
PermitTTY no
""")
        subprocess.run([sshd, "-t", "-f", str(cfg)], check=True)
        sshd_log = (root / "sshd.log").open("w+")
        stack.callback(sshd_log.close)
        daemon = subprocess.Popen([sshd, "-D", "-e", "-f", str(cfg)], stderr=sshd_log)
        stack.callback(stop, daemon)
        try:
            wait_open(port, daemon)
            backend = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Echo)
            backend.daemon_threads = True
            worker(backend)
            stack.callback(backend.server_close)
            stack.callback(backend.shutdown)
            start = free_span()
            c = Config(root / "database.sqlite3", keys, 0, start, start + 6, "http://127.0.0.1",
                       password_hash("fixture-password-not-for-use"), "127.0.0.1", port, operator,
                       {"test": Device("test", "test", backend.server_address[1])}, True)
            svc = Service(c)
            stack.callback(svc.close)
            svc.mutate("intake", {"value": "1"})
            svc.mutate("enabled", {"value": "1"})

            def approve(name):
                invite = svc.mutate("invite", {"device": "test"})
                receipt = svc.store.apply(invite, name, (root / f"{name}.pub").read_text().strip())
                pending = svc.store.receipt(receipt)
                svc.mutate("approved", {"id": str(pending["id"])})
                return svc.store.receipt(receipt)

            approved = [approve(name) for name in ("alice", "bob")]

            def ssh(name, target, *, shell=False):
                local = free()
                args = ["ssh", "-i", str(root / name), "-p", str(port), "-o", "BatchMode=yes",
                        "-o", "IdentitiesOnly=yes", "-o", "ExitOnForwardFailure=yes",
                        "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={known}"]
                if shell:
                    return subprocess.run(args + [f"{operator}@127.0.0.1", "true"], capture_output=True, timeout=6)
                args += ["-NT", "-L", f"127.0.0.1:{local}:127.0.0.1:{target}", f"{operator}@127.0.0.1"]
                p = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                stack.callback(p.stderr.close)
                stack.callback(stop, p)
                return p, local

            a, b = approved
            def echo(s):
                msg = b"adb-fixture"
                s.sendall(msg)
                response = bytearray()
                while len(response) < len(msg):
                    chunk = s.recv(len(msg) - len(response))
                    if not chunk:
                        break
                    response.extend(chunk)
                assert response == msg

            def ready_tunnel(name, target):
                process, local = ssh(name, target)
                wait_open(local, process)
                # A local TCP listener is not equivalent to a usable SSH channel. Give the
                # runner a bounded window to complete an application round trip before testing revocation.
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    try:
                        with conn(local) as probe:
                            echo(probe)
                        return process, local
                    except (OSError, AssertionError):
                        if process.poll() is not None:
                            raise RuntimeError(f"SSH client exited: {process.stderr.read().decode(errors='replace')}")
                        time.sleep(0.1)
                raise RuntimeError(f"SSH channel not usable for {name}; gateway snapshot: {svc.gate.snapshot()}")

            pa, a_local = ready_tunnel("alice", a["port"])
            pb, b_local = ready_tunnel("bob", b["port"])

            def closed(s):
                try:
                    assert s.recv(1) == b""
                except (ConnectionResetError, ConnectionAbortedError):
                    pass

            with conn(a_local) as a_stream, conn(b_local) as b_stream:
                echo(a_stream)
                echo(b_stream)
                assert ssh("alice", 0, shell=True).returncode != 0, "Shell unexpectedly available"
                forbidden, bad_local = ssh("alice", b["port"])
                wait_open(bad_local, forbidden)
                with conn(bad_local) as denied:
                    closed(denied)
                print("SSH: per-key destination policy and no-shell restriction verified", flush=True)
                svc.mutate("revoked", {"id": str(a["id"])})
                closed(a_stream)
                with conn(a_local) as stale:
                    closed(stale)
                p, _ = ssh("alice", a["port"])
                assert p.wait(timeout=6) != 0, "Revoked key re-authenticated"
                echo(b_stream)
                print("SSH: active A disconnected, stale and new sessions denied, B unaffected", flush=True)
        except Exception:
            sshd_log.seek(0)
            print(sshd_log.read()[-5000:])
            raise


if __name__ == "__main__":
    run()
