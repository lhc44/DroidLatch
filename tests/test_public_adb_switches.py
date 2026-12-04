import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from droidlatch.service import Service
from droidlatch.store import PolicyError, Store


class PublicAdbSwitchTests(unittest.TestCase):
    def test_stable_slots_pause_and_opt_in(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "state.sqlite3"
            store = Store(path, 25000, 45000)
            service = Service.__new__(Service)
            service.c = SimpleNamespace(managed=None, public_adb=SimpleNamespace(
                ports={"mi11": 17446}, bridge_start=None, device_ports=(17447, 17448)))
            service.store = store
            service.devices = {k: None for k in ("mi11", "k80", "another")}
            service.paused_devices = set()
            pool = (17447, 17448)
            self.assertEqual(service.public_adb_switches(), {"mi11": True, "k80": False, "another": False})
            self.assertEqual(service.public_ports(), {"mi11": 17446})
            store.set_public_adb("k80", True, pool=pool)
            self.assertEqual(service.public_ports(), {"mi11": 17446, "k80": 17447})
            store.set_public_adb("k80", False, pool=pool)
            store.set_public_adb("another", True, pool=pool)
            self.assertEqual(service.public_ports(), {"mi11": 17446, "another": 17448})
            store.set_public_adb("k80", True, pool=pool)
            store.set_public_adb("mi11", False, fixed=True)
            service.store = Store(path, 25000, 45000)
            self.assertEqual(service.public_ports(), {"k80": 17447, "another": 17448})
            service.paused_devices.add("k80")
            self.assertEqual(service.public_ports(), {"another": 17448})
            del service.devices["k80"]
            service.devices["new-phone"] = None
            with self.assertRaises(PolicyError):
                service.store.set_public_adb("new-phone", True, pool=pool)
