import os, tempfile, time, unittest
from pathlib import Path
from gi.repository import Gio, GLib
from icloud_sync import client, service
from icloud_sync.errors import ErrorKind, RcloneError

class FakeCore:
    def status(self): return {"state": "idle"}
    def list(self, path): return {"items": [path], "stale": False}
    def open(self, path): raise RcloneError(ErrorKind.AUTH, "x")
    def move(self, a, b): raise FileExistsError("b é.txt")
    def search(self, text): time.sleep(0.5); return text
    def begin_sign_in(self, *a): raise KeyError("hunter2")
    def secret(self): return "no"

def spin(until, seconds=5):
    end, context = time.monotonic() + seconds, GLib.MainContext.default()
    while not until() and time.monotonic() < end:
        context.iteration(False); time.sleep(0.002)
    return until()

class ServiceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # The real session bus, under a name only this test uses.
        name = f"io.github.icloudsync.Test{os.getpid()}"
        address = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None)
        flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
        a, b = (Gio.DBusConnection.new_for_address_sync(address, flags, None, None) for _ in "ab")
        cls.service = service.Service(FakeCore(), a); cls.client = client.Service(b, name)
        owned = []
        Gio.bus_own_name_on_connection(a, name, Gio.BusNameOwnerFlags.NONE, lambda *_: owned.append(1), None)
        assert spin(lambda: owned)

    def ask(self, *args):
        out = []
        self.client.call(*args, done=lambda r: out.append(("ok", r)), failed=lambda m, k: out.append((k, m)))
        self.assertTrue(spin(lambda: out)); return out[0]

    def test_round_trip(self):
        self.assertEqual(self.ask("list", "a é"), ("ok", {"items": ["a é"], "stale": False}))

    def test_errors_are_plain(self):
        self.assertEqual(self.ask("open", "x")[0], "auth")
        self.assertEqual(self.ask("move", "a", "b"), ("other", "“b é.txt” already exists here."))

    def test_only_listed_methods_and_no_secrets(self):
        self.assertEqual(self.ask("secret")[1], "Unknown request.")
        with self.assertLogs("icloud-sync") as logs:
            self.assertNotIn("hunter2", self.ask("begin_sign_in", "a", "b")[1])
        self.assertNotIn("hunter2", str(logs.output))

    def test_slow_call_does_not_block(self):
        order = []
        self.client.call("search", "s", done=lambda _: order.append("slow"))
        self.client.call("list", "", done=lambda _: order.append("fast"))
        spin(lambda: len(order) == 2); self.assertEqual(order, ["fast", "slow"])

    def test_changed_signal(self):
        got = []; self.client.on_changed(got.append); self.ask("status")
        self.service.changed(); self.assertTrue(spin(lambda: got)); self.assertEqual(got[0], {"state": "idle"})

    def test_watcher_sees_new_nested_files(self):
        with tempfile.TemporaryDirectory() as d:
            hits = []; w = service.Watcher(lambda: hits.append(1)); w.watch(d)
            (Path(d) / "sub").mkdir(); self.assertTrue(spin(lambda: str(Path(d) / "sub") in w.monitors))
            hits.clear(); (Path(d) / "sub" / "f").write_text("x")
            self.assertTrue(spin(lambda: hits)); w.watch(None)
