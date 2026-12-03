"""Called directly by OpenSSH as unprivileged droidkeys."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from droidlatch.gateway import get_key_lines  # noqa: E402

if len(sys.argv) == 2:
    for line in get_key_lines(Path("/var/lib/droidlatch-keys/authorized.map"), sys.argv[1]):
        print(line)
