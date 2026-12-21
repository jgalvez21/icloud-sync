"""No syncing while a game is running: it waits, or stops and carries on afterwards."""
import threading, time, unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock
from icloud_sync import gaming
from icloud_sync.core import Core
from icloud_sync.errors import ErrorKind, RcloneError
from icloud_sync.settings import Settings
from tests.helpers import RcloneCase


class FindGameTest(unittest.TestCase):
    def proc(self, tmp, *commands):
        for pid, words in enumerate(commands, 100):
            (tmp / str(pid)).mkdir(); (tmp / str(pid) / "cmdline").write_bytes(b"\0".join(w.encode() for w in words) + b"\0")
        (tmp / "self").mkdir(); (tmp / "uptime").write_text("1")
        return tmp

    def test_a_steam_game(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            proc = self.proc(Path(d), ["/usr/bin/steam"], ["/home/x/.steam/ubuntu12_32/reaper", "SteamLaunch", "AppId=570", "--", "game"])
            self.assertEqual(gaming.steam_game(proc), "570")

    def test_steam_open_without_a_game(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            proc = self.proc(Path(d), ["/usr/bin/steam"], ["steamwebhelper", "--type=renderer"], ["bash"])
            self.assertIsNone(gaming.steam_game(proc))

    def test_gamemode_missing_is_not_a_game(self):
        with mock.patch.object(gaming, "_gamemode_clients", return_value=0):
            self.assertIsNone(gaming.Watcher(proc=Path("/nonexistent")).playing())
        with mock.patch.object(gaming, "_gamemode_clients", return_value=1):
            self.assertEqual(gaming.Watcher(proc=Path("/nonexistent")).playing(), "a game")


class WhilePlayingTest(RcloneCase):
    def setUp(self):
        super().setUp()
        self.cloud = self.tmp / "cloud"; (self.cloud / "Work").mkdir(parents=True); self.local = self.tmp / "Work"; self.notes = []
        for i in range(5): (self.cloud / "Work" / f"f{i}").write_text(str(i))
        settings = Settings(self.tmp / "s.json"); settings.update(signed_in=datetime.now(timezone.utc).isoformat())
        self.game = None
        self.core = Core(self.rc, settings, self.tmp / "data", base=str(self.cloud), machine="laptop",
                         notify=lambda *a: self.notes.append(a), online=lambda: True, playing=lambda: self.game)
        self.core.setup_sync("Work", str(self.local)); self.core.tick()
        self.assertEqual(self.core.status()["state"], "idle"); self.notes.clear()

    def test_waits_until_the_game_closes(self):
        (self.cloud / "Work/new.txt").write_text("n"); self.game = "570"
        self.core.sync_now(); self.core.tick()
        self.assertEqual(self.core.status()["state"], "gaming"); self.assertFalse((self.local / "new.txt").exists())
        self.game = None; self.core.tick()
        self.assertEqual(self.core.status()["state"], "idle"); self.assertTrue((self.local / "new.txt").exists())

    def test_a_game_starting_stops_the_sync_quietly(self):
        (self.cloud / "Work/new.txt").write_text("n"); started = threading.Event(); real = self.rc._call_job
        def slow(command, params, **kw):
            if command == "sync/bisync":
                started.set(); time.sleep(1.5)       # the game starts meanwhile
                if self.rc.keep_going():
                    raise RcloneError(ErrorKind.OTHER, self.rc.keep_going())
            return real(command, params, **kw)
        with mock.patch.object(self.rc, "_call_job", side_effect=slow):
            self.core.sync_now(); t = threading.Thread(target=self.core.tick); t.start()
            started.wait(5); self.game = "570"; t.join(10)
        s = self.core.status()
        self.assertEqual((s["state"], [n for n in self.notes if n[0] != "synced"]), ("gaming", []))
        self.game = None; self.core.tick()      # carries on straight away, not at the next routine check
        self.assertEqual(self.core.status()["state"], "idle"); self.assertTrue((self.local / "new.txt").exists())
