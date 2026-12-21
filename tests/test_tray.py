"""The top-bar icon, on the real session bus but never registered with the real top bar."""
import glob, os, shutil, subprocess, time, unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone
from gi.repository import Gio, GLib
from icloud_sync.tray import MENU, MENU_PATH, ITEM, ITEM_PATH, Tray
from tests.test_service import spin

STATUS = {"state": "idle", "days_left": 23, "last_sync": (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(), "conflicts": 0, "skipped": []}

class TrayTest(unittest.TestCase):
    def setUp(self):
        address = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None)
        flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
        self.ours, self.bar = (Gio.DBusConnection.new_for_address_sync(address, flags, None, None) for _ in "ab")
        self.watcher, self.registered, self.done = f"io.github.icloudsync.Watcher{os.getpid()}", [], []
        info = Gio.DBusNodeInfo.new_for_xml('<node><interface name="org.kde.StatusNotifierWatcher"><method name="RegisterStatusNotifierItem"><arg type="s" direction="in"/></method></interface></node>').interfaces[0]
        self.bar.register_object("/StatusNotifierWatcher", info, lambda c, s, p, i, m, a, inv: (self.registered.append(a.unpack()[0]), inv.return_value(None)), None, None)
        self.tray = Tray(self.ours, lambda name, token: self.done.append((name, token)), watcher=self.watcher); self.tray.update(STATUS)
        self.owner = Gio.bus_own_name_on_connection(self.bar, self.watcher, Gio.BusNameOwnerFlags.NONE, None, None)
        self.assertTrue(spin(lambda: self.registered))
        self.addCleanup(lambda: (self.tray.stop(), Gio.bus_unown_name(self.owner)))

    def ask(self, path, interface, method, args=None):
        out = []
        self.bar.call(self.registered[0], path, interface, method, args, None, 0, 3000, None, lambda c, r: out.append(c.call_finish(r).unpack()))
        self.assertTrue(spin(lambda: out)); return out[0]

    def prop(self, name): return self.ask(ITEM_PATH, "org.freedesktop.DBus.Properties", "Get", GLib.Variant("(ss)", (ITEM, name)))[0]
    def menu(self): return [(i[0], i[1]) for i in self.ask(MENU_PATH, MENU, "GetLayout", GLib.Variant("(iias)", (0, -1, [])))[1][2]]
    def labels(self): return [p.get("label") for _, p in self.menu() if p.get("type") != "separator"]
    def click(self, label):
        number = next(n for n, p in self.menu() if p.get("label") == label)
        self.ask(MENU_PATH, MENU, "Event", GLib.Variant("(isvu)", (number, "clicked", GLib.Variant("i", 0), 0)))
        spin(lambda: self.done); return self.done.pop()

    def test_icon_and_menu(self):
        self.assertEqual((self.prop("IconName"), self.prop("Status"), self.prop("Menu"), self.prop("ItemIsMenu")), ("ics-cloud-symbolic", "Active", MENU_PATH, True))
        self.assertTrue(os.path.exists(self.prop("IconThemePath") + "/hicolor/scalable/actions/ics-cloud-symbolic.svg"))
        self.assertEqual(self.labels(), ["Last synced 5 minutes ago", "Sign-in: 23 days left", "Open iCloud Sync", "Sync now", "Pause syncing"])
        self.assertEqual([self.click(l)[0] for l in ("Open iCloud Sync", "Sync now", "Pause syncing")], ["open", "sync_now", "pause"])

    def test_states(self):
        for state, icon, first, extra, action in (("syncing", "ics-syncing-symbolic", "Checking iCloud", None, None), ("auth", "ics-problem-symbolic", "Your iCloud sign-in has ended", "Sign in again", "show:renew"),
                ("mass_delete", "ics-problem-symbolic", "Syncing needs your decision", "Review", "show:mass_delete"), ("paused", "ics-waiting-symbolic", "Syncing is paused", "Resume syncing", "resume"),
                ("offline", "ics-waiting-symbolic", "Offline", None, None), ("no_folder", "ics-cloud-symbolic", "Nothing is synced yet", "Choose files", "show:setup"), ("signed_out", "ics-problem-symbolic", "Not signed in", None, None),
                ("keyring", "ics-problem-symbolic", "Unlock your keyring", None, None), ("error", "ics-problem-symbolic", "Syncing isn't working", "Pause syncing", "pause")):
            self.tray.update({**STATUS, "state": state}); labels = self.labels()
            self.assertEqual((self.prop("IconName"), labels[0]), (icon, first))
            if extra: self.assertEqual(self.click(extra)[0], action)
            self.assertEqual("Sync now" in labels, state in ("syncing", "offline", "error")); self.assertIn("Open iCloud Sync", labels)

    def test_icon_fills_up(self):
        p = dict(done=1240, files=10182, bytes_done=20e9, bytes=40e9, seconds_left=2300, listed=1); self.tray.update({**STATUS, "state": "syncing", "progress": p})
        self.assertEqual((self.prop("IconName"), self.labels()[0]), ("ics-progress-4-symbolic", "Syncing 1,240 of 10,182 files, 20.0 GB of 40.0 GB, about 38 min left"))
        self.assertEqual(self.labels()[1], "Waiting for iCloud to respond"); self.tray.update({**STATUS, "state": "syncing", "progress": {**p, "speed": 12_400_000}}); self.assertEqual(self.labels()[1], "12.4 MB/s")
        self.tray.update({**STATUS, "state": "syncing", "progress": {**p, "still": 180}}); self.assertEqual(self.labels()[1], "Stuck: nothing has moved for 3 min"); self.assertEqual(self.click("Restart syncing")[0], "restart_sync")
        self.tray.update({**STATUS, "next_try": time.time() + 660}); self.assertEqual(self.labels()[1], "Next check in about 11 min")
        for n in range(9): self.assertTrue(os.path.exists(self.prop("IconThemePath") + f"/hicolor/scalable/actions/ics-progress-{n}-symbolic.svg"))

    def test_top_bar_finds_the_icons(self):
        mutter = sorted(glob.glob("/usr/lib/*/mutter-*"))
        if not mutter or not shutil.which("gjs"): self.skipTest("needs GNOME Shell")
        where = f"/usr/lib/gnome-shell:{mutter[-1]}"; names = [f"ics-{n}-symbolic" for n in ("cloud", "syncing", "waiting", "problem", *(f"progress-{i}" for i in range(9)))]
        out = subprocess.run(["gjs", "-m", str(Path(__file__).with_name("st_icons.js")), self.prop("IconThemePath"), *names], env={**os.environ, "GI_TYPELIB_PATH": where, "LD_LIBRARY_PATH": where}, capture_output=True, text=True, timeout=30)
        self.assertEqual(out.stdout.count(".svg"), len(names), out.stdout + out.stderr)

    def test_group_calls(self):
        ids = [n for n, _ in self.menu()]
        self.assertEqual(len(self.ask(MENU_PATH, MENU, "GetGroupProperties", GLib.Variant("(aias)", (ids, [])))[0]), len(ids))
        self.assertEqual(self.ask(MENU_PATH, MENU, "AboutToShow", GLib.Variant("(i)", (0,))), (True,))
        self.ask(MENU_PATH, MENU, "EventGroup", GLib.Variant("(a(isvu))", ([(ids[-1], "clicked", GLib.Variant("i", 0), 0)],))); self.assertTrue(spin(lambda: self.done))

    def test_returns_when_the_top_bar_restarts(self):
        Gio.bus_unown_name(self.owner); spin(lambda: False, .3)
        self.owner = Gio.bus_own_name_on_connection(self.bar, self.watcher, Gio.BusNameOwnerFlags.NONE, None, None); self.assertTrue(spin(lambda: len(self.registered) == 2))
