"""Run the controller against Linux processes and mock Android system interfaces."""
from pathlib import Path
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest


ANDROID = Path(__file__).resolve().parents[1] / "android"


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc") and shutil.which("flock"),
                     "Linux /proc, cc and flock required")
class PhoneTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="dl-phone-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        mocks = self.root / "mock-bin"
        mocks.mkdir()
        self.env = dict(os.environ, PATH=f"{mocks}:{os.environ['PATH']}", TEST_ROOT=str(self.root))
        self.script = self.root / "droidlatch-phone.sh"
        self.boot = self.root / "service.d-droidlatch.sh"
        for target in (self.script, self.boot):
            code = (ANDROID / target.name).read_text(encoding="utf-8")
            code = code.replace("/data/adb/droidlatch", str(self.root)).replace("/system/bin/sh", "/bin/sh")
            code = code.replace("/system/bin/wadbd", str(mocks / "wadbd"))
            target.write_text(code, encoding="utf-8")
            target.chmod(0o700)
        self.stub(mocks / "id", "echo 0")
        self.stub(mocks / "sleep", "exec /bin/sleep 0.2")
        self.stub(mocks / "iptables", "[ ! -e \"$TEST_ROOT/broken-firewall\" ]")
        self.stub(mocks / "ip6tables", "[ ! -e \"$TEST_ROOT/broken-firewall\" ]")
        self.stub(mocks / "ss", '''
if [ -f "$TEST_ROOT/port" ]; then printf 'LISTEN 0 4 127.0.0.1:%s 0.0.0.0:*\\n' "$(cat "$TEST_ROOT/port")"; fi
''')
        self.stub(mocks / "getprop", '''
case "$1" in
  ro.adb.secure|sys.boot_completed) echo 1;;
  init.svc.adbd) echo running;;
  service.adb.tcp.port) if [ -f "$TEST_ROOT/port" ]; then cat "$TEST_ROOT/port"; else echo -1; fi;;
esac
''')
        self.stub(mocks / "wadbd", '''
case "$1" in
  on) echo "$2" > "$TEST_ROOT/port"; exit 1;;
  off) rm -f "$TEST_ROOT/port";;
esac
''')
        (self.root / "frpc.toml").touch()
        (self.root / "ca.crt").write_text("test-only")
        subprocess.run(["cc", "-x", "c", "-", "-o", str(self.root / "frpc")], check=True, text=True,
                       input="""#include <unistd.h>
#include <string.h>
int main(int argc, char **argv) {
    if (argc > 1 && strcmp(argv[1], "verify") == 0) return 0;
    for (;;) pause();
}
""")
        self.addCleanup(self.call, "rollback")

    @staticmethod
    def stub(path, code):
        path.write_text("#!/bin/sh\n" + code + "\n")
        path.chmod(0o700)

    def call(self, *args, script=None, check=True):
        return subprocess.run(["/bin/sh", str(script or self.script), *args], stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, env=self.env, text=True, check=check, timeout=12)

    def active(self, name, marker):
        try:
            pid = int((self.root / f"{name}.pid").read_text())
            line = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
            return pid if marker.encode() in line else None
        except (OSError, ValueError):
            return None

    def wait_for(self, predicate):
        deadline = time.monotonic() + 8
        while not (value := predicate()):
            self.assertLess(time.monotonic(), deadline, "condition never met")
            time.sleep(0.04)
        return value

    def test_recover_processes_pause_boot_resume_and_rollback(self):
        self.call("enable-boot")
        self.call(script=self.boot)
        first = self.wait_for(lambda: self.active("frpc", str(self.root / "frpc")))
        watchdog = self.wait_for(lambda: self.active("supervisor", "supervise"))
        os.kill(first, signal.SIGKILL)
        second = self.wait_for(lambda: (p := self.active("frpc", str(self.root / "frpc"))) and p != first and p)
        old_worker = self.wait_for(lambda: self.active("worker", "run"))
        os.kill(old_worker, signal.SIGKILL)
        self.wait_for(lambda: (p := self.active("frpc", str(self.root / "frpc"))) and p != second)
        self.assertEqual(self.active("supervisor", "supervise"), watchdog)
        self.assertFalse(Path(f"/proc/{second}/cmdline").exists() and
                         Path(f"/proc/{second}/cmdline").read_bytes())
        self.call("stop")
        self.call(script=self.boot)
        self.call("boot")
        self.assertIsNone(self.active("supervisor", "supervise"))
        self.assertFalse((self.root / "port").exists())
        self.assertTrue((self.root / "enable-on-boot").exists())
        self.call("start")
        self.wait_for(lambda: self.active("frpc", str(self.root / "frpc")))
        (self.root / "broken-firewall").touch()
        self.wait_for(lambda: not (self.root / "port").exists())
        self.assertIsNone(self.active("frpc", str(self.root / "frpc")))
        self.call("rollback")
        self.assertFalse((self.root / "enable-on-boot").exists())
        self.assertTrue((self.root / "paused").exists())
