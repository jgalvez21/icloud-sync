"""Going easy on Apple's servers, and saying how a long sync is getting on."""
import os, threading, time
from datetime import datetime, timezone
from unittest import mock
from icloud_sync.core import Core
from icloud_sync.errors import ErrorKind, RcloneError
from icloud_sync.settings import Settings
from icloud_sync.sync import Scheduler
from tests.helpers import RcloneCase

class RequestsTest(RcloneCase):
    def setUp(self):
        super().setUp(); self.cloud = self.tmp / "cloud"; self.cloud.mkdir(); self.local = self.tmp / "all"; self.notes = []
        for i in range(10): (self.cloud / f"f{i}").write_text(str(i))
        Settings(self.tmp / "s.json").update(signed_in=datetime.now(timezone.utc).isoformat())
        self.core = Core(self.rc, Settings(self.tmp / "s.json"), self.tmp / "data", base=str(self.cloud), machine="laptop", notify=lambda *a: self.notes.append(a), online=lambda: True)

    def listings(self, run):
        real, seen = self.rc.call, []
        def call(command, params, *a, **k):
            if command == "operations/list" and params["fs"] == str(self.cloud) and params["opt"].get("recurse"): seen.append(1)
            return real(command, params, *a, **k)
        with mock.patch.object(self.rc, "call", side_effect=call): run()
        return len(seen)

    def test_empty_folder_needs_no_comparison(self):
        p = {}
        self.assertEqual(self.listings(lambda: p.update(self.core.preview_sync("", str(self.local)))), 0); self.assertTrue(p["empty"] and p["fits"])
        self.core.setup_sync("", str(self.local)); self.assertEqual(self.listings(self.core.tick), 0)
        self.assertEqual((len(list(self.local.iterdir())), self.core.status()["state"]), (10, "idle"))

    def test_folder_with_files_is_compared_once(self):
        self.local.mkdir(); (self.local / "f1").write_text("mine, longer")
        self.assertEqual(self.listings(lambda: self.assertFalse(self.core.preview_sync("", str(self.local))["empty"])), 1)
        self.core.setup_sync("", str(self.local)); self.assertEqual(self.listings(self.core.tick), 1)
        self.assertEqual({(self.local / n).read_text() for n in ("f1", "f1 (conflict from laptop)")}, {"1", "mine, longer"})

    def test_waits_longer_after_each_failure(self):
        self.core.setup_sync("", str(self.local)); tries, now = [], [1000.0]
        with mock.patch.object(self.rc, "_call_job", side_effect=RcloneError(ErrorKind.OTHER, "503 Service Unavailable")), mock.patch("icloud_sync.core.time.monotonic", side_effect=lambda: now[0]), \
                mock.patch.object(self.core.__class__, "_sync", autospec=True, side_effect=lambda c, how=None, real=Core._sync: (tries.append(now[0]), real(c, how))):
            for _ in range(4000): self.core.tick(); now[0] += 1
        gaps = [round(b - a) for a, b in zip(tries, tries[1:])]; self.assertEqual(gaps[:6], [30, 60, 120, 240, 480, 900]); self.assertEqual(max(gaps), 900)

    def test_checks_a_large_drive_less_often(self):
        now, runs = [0.0], []
        def run(): runs.append(now[0]); now[0] += 50
        s = Scheduler(run, clock=lambda: now[0]); s.tick()
        now[0] = 50 + 740; s.tick(); self.assertEqual(len(runs), 1); now[0] = 50 + 750; s.tick(); self.assertEqual(len(runs), 2)
        s.changed(); now[0] = 850 + 99; s.tick(); self.assertEqual(len(runs), 2); now[0] = 850 + 100; s.tick(); self.assertEqual(len(runs), 3)
        s.sync_now(); s.tick(); self.assertEqual(len(runs), 4)

    def test_progress_while_downloading(self):
        for i in range(40): (self.cloud / f"g{i}").write_bytes(os.urandom(400_000))
        real = self.rc._call_job; self.assertIsNone(self.core.status()["progress"])
        self.rc._post("options/set", {"main": {"BwLimit": "6M"}}, 5) if self.rc.start() is None else None
        self.rc._post("core/bwlimit", {"rate": "6M"}, 5); self.addCleanup(lambda: self.rc._post("core/bwlimit", {"rate": "off"}, 5))
        self.core.setup_sync("", str(self.local)); t = threading.Thread(target=self.core.tick); t.start(); seen = []
        while t.is_alive():
            if self.core.update_progress(): seen.append(self.core.status()["progress"])
            time.sleep(.1)
        t.join(); busy = [p for p in seen if p and p["files"]]
        self.assertTrue(busy); p = busy[-1]; self.assertTrue(0 < p["done"] <= p["files"] and 0 < p["bytes_done"] <= p["bytes"]); self.assertIsNone(self.core.status()["progress"])

    def test_speed_waiting_and_stuck(self):
        now = [100.0]; p = dict(done=1, files=9, bytes_done=0, bytes=90e6, seconds_left=5, listed=9, steps=0)
        self.core._syncing = True; self.core.settings.update(sync_path="", local_path=str(self.local))
        with mock.patch("icloud_sync.core.time.monotonic", side_effect=lambda: now[0]), mock.patch.object(self.rc, "progress", side_effect=lambda: dict(p)):
            self.core.update_progress()
            for _ in range(5): now[0] += 3; p["bytes_done"] += 6_000_000; self.core.update_progress()
            self.assertEqual((self.core._progress["speed"], self.core._progress["still"]), (2_000_000, 0))
            now[0] += 16; self.core.update_progress(); self.assertEqual((self.core._progress["speed"], self.core._progress["still"]), (0, 0))
            self.rc.progress.side_effect = RcloneError(ErrorKind.OTHER, "no answer"); now[0] += 170; self.assertTrue(self.core.update_progress()); self.assertEqual(self.core._progress["still"], 180)
            self.rc.progress.side_effect = lambda: dict(p, steps=1); self.core.update_progress(); self.assertEqual(self.core._progress["still"], 0)

    def test_restarting_carries_on(self):
        for i in range(40): (self.cloud / f"g{i}").write_bytes(os.urandom(400_000))
        self.core.setup_sync("", str(self.local)); self.rc.start(); self.rc._post("core/bwlimit", {"rate": "4M"}, 5); self.addCleanup(lambda: self.rc._post("core/bwlimit", {"rate": "off"}, 5))
        t = threading.Thread(target=self.core.tick); t.start(); time.sleep(1); self.assertTrue(self.core.syncing); self.core.restart_sync(); t.join(10)
        self.assertEqual(self.notes, []); self.rc._post("core/bwlimit", {"rate": "off"}, 5); self.core.tick()
        s = self.core.status(); self.assertEqual((s["state"], len(list(self.local.iterdir())), s["skipped"]), ("idle", 50, [])); self.core.scheduler.sync_now(); self.core.tick()
        self.assertAlmostEqual(self.core.status()["next_try"] - time.time(), 300, delta=5)

    def test_one_slow_sync_does_not_delay_the_next_for_hours(self):
        now, runs = [0.0], []
        def run(): runs.append(now[0]); now[0] += 400
        s = Scheduler(run, clock=lambda: now[0]); s.tick(); self.assertEqual(s.seconds_until_next(), 1800)
        now[0] += 1799; self.assertFalse(s.tick()); now[0] += 1; self.assertTrue(s.tick())
        s.changed(); now[0] += 299; self.assertFalse(s.tick()); now[0] += 1; self.assertTrue(s.tick())

    def test_stops_before_the_disk_is_full(self):
        for i in range(40): (self.cloud / f"g{i}").write_bytes(os.urandom(400_000))
        self.core.setup_sync("", str(self.local)); self.rc.start(); self.rc._post("core/bwlimit", {"rate": "6M"}, 5); self.addCleanup(lambda: self.rc._post("core/bwlimit", {"rate": "off"}, 5))
        with mock.patch.object(self.core, "_free_bytes", return_value=1000): self.core.tick()
        s = self.core.status(); self.assertEqual(s["state"], "error"); self.assertIn("almost full", s["message"]); self.assertEqual(s["skipped"], [])
        self.core.sync_now(); self.core.tick(); self.assertEqual((self.core.status()["state"], len(list(self.local.iterdir()))), ("idle", 50))
