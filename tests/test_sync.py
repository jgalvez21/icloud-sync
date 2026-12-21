import os, shutil, unittest
from unittest import mock
from icloud_sync.errors import ErrorKind, RcloneError
from icloud_sync.sync import Scheduler, Syncer
from tests.helpers import RcloneCase

class SyncTest(RcloneCase):
    def setUp(self):
        super().setUp()
        self.a, self.b = self.tmp / "local", self.tmp / "cloud"
        self.a.mkdir(); self.b.mkdir()
        for i in range(10):
            (self.a / f"f{i}").write_text(str(i))
        (self.a / "report.docx").write_text("v1")
        self.rec = self.tmp / "rec"
        self.s = Syncer(self.rc, self.a, str(self.b), "laptop", self.rec, self.tmp / "state")
        self.assertTrue(self.s.resync().ok)

    def tree(self, side):
        return {f.name: f.read_text() for f in side.iterdir()}

    def test_changes_pass_both_ways(self):
        (self.a / "new a").write_text("a"); (self.b / "new b").write_text("b")
        (self.a / "f0").write_text("edited"); (self.a / "f1").unlink(); (self.b / "f2").unlink()
        r = self.s.run()
        self.assertTrue(r.ok); self.assertEqual(r.conflicts, [])
        self.assertEqual(self.tree(self.a), self.tree(self.b))
        t = self.tree(self.a)
        self.assertEqual((t["new a"], t["new b"], t["f0"]), ("a", "b", "edited"))
        self.assertNotIn("f1", t); self.assertNotIn("f2", t)
        self.assertEqual([f.read_text() for f in self.rec.rglob("f2")], ["2"])

    def test_conflict_keeps_both_with_good_names(self):
        (self.a / "report.docx").write_text("mine!"); (self.b / "report.docx").write_text("theirs!!")
        r = self.s.run()
        self.assertEqual(r.conflicts, ["report (conflict from laptop).docx"])
        for side in (self.a, self.b):
            t = self.tree(side)
            self.assertEqual((t["report.docx"], t["report (conflict from laptop).docx"]), ("theirs!!", "mine!"))
            self.assertEqual(len(t), 12)
        again = self.s.run()
        self.assertTrue(again.ok); self.assertEqual(again.conflicts, [])
        self.assertEqual(self.tree(self.a), self.tree(self.b))

    def test_mass_delete_stops_then_can_be_allowed(self):
        for i in range(8):
            (self.a / f"f{i}").unlink()
        r = self.s.run()
        self.assertEqual((r.ok, r.kind), (False, ErrorKind.MASS_DELETE))
        self.assertEqual(len(self.tree(self.b)), 11)
        self.assertTrue(self.s.run(allow_mass_delete=True).ok)
        self.assertEqual(len(self.tree(self.b)), 3)

    def test_every_file_edited_still_syncs(self):
        for f in self.a.iterdir():
            f.write_text("edited " + f.name)
        self.assertTrue(self.s.run().ok)
        self.assertEqual(self.tree(self.a), self.tree(self.b))
        self.assertEqual(self.tree(self.b)["f0"], "edited f0")

    def test_every_file_edited_and_most_deleted_still_stops(self):
        for i in range(8):
            (self.a / f"f{i}").unlink()
        for f in self.a.iterdir():
            f.write_text("edited " + f.name)
        self.assertEqual(self.s.run().kind, ErrorKind.MASS_DELETE)
        self.assertEqual(len(self.tree(self.b)), 11)

    def test_one_bad_file_does_not_stop_the_rest(self):
        odd = "bad [x] {é}*.pages"
        (self.b / odd).write_text("secret"); (self.b / odd).chmod(0)
        (self.b / "good").write_text("g"); (self.a / "up").write_text("u")
        r = self.s.run()
        self.assertTrue(r.ok, r.detail); self.assertEqual(r.skipped, [odd])
        self.assertEqual(((self.a / "good").read_text(), (self.b / "up").read_text()), ("g", "u"))
        self.assertEqual(self.s.run().skipped, [odd])
        (self.b / odd).chmod(0o644); self.s.retry_skipped()
        self.assertEqual(self.s.run().skipped, []); self.assertEqual((self.a / odd).read_text(), "secret")

    def test_lost_connection_midway_heals_itself(self):
        (self.b / "new").write_text("n"); (self.b / "f3").unlink()
        real = self.rc.call
        def drop(command, params, *a, **k):
            if command != "sync/bisync":
                return real(command, params, *a, **k)
            for f in (self.tmp / "state" / "bisync").glob("*.lst"):   # what rclone does on a critical error
                f.rename(f.with_name(f.name + "-err"))
            raise RcloneError(ErrorKind.OFFLINE, "no such host")
        with mock.patch.object(self.rc, "call", side_effect=drop):
            self.assertEqual(self.s.run().kind, ErrorKind.OFFLINE)
        r = self.s.run(); self.assertTrue(r.ok, r.detail)
        self.assertEqual(self.tree(self.a), self.tree(self.b)); self.assertNotIn("f3", self.tree(self.a))

    def test_bad_file_during_first_sync(self):
        c = self.tmp / "c"; c.mkdir(); (self.b / "bad").write_text("x"); (self.b / "bad").chmod(0)
        s = Syncer(self.rc, c, str(self.b), "two", self.tmp / "r2", self.tmp / "s2")
        r = s.resync(); self.assertTrue(r.ok, r.detail)
        self.assertEqual((r.skipped, len(self.tree(c))), (["bad"], 11))
        self.assertTrue(s.run().ok); self.assertTrue((self.b / "bad").exists())

    def test_missing_or_replaced_folder_never_syncs(self):
        moved = self.tmp / "moved"; self.a.rename(moved)
        for make in (False, True):
            if make:
                self.a.mkdir()
            with mock.patch.object(self.rc, "call") as call:
                r = self.s.run(allow_mass_delete=True)
            self.assertEqual((r.ok, r.kind), (False, ErrorKind.OTHER))
            call.assert_not_called()
        self.assertEqual(len(self.tree(self.b)), 11)

    def test_old_recovery_copies_are_removed(self):
        for name, age in (("old", 31), ("recent", 29)):
            d = self.rec / name; d.mkdir(parents=True); (d / "f").write_text("x")
            t = __import__("time").time() - age * 86400; os.utime(d, (t, t))
        self.s.run()
        self.assertEqual([(self.rec / n).exists() for n in ("old", "recent")], [False, True])

class SchedulerTest(unittest.TestCase):
    def setUp(self):
        self.now, self.runs = 0.0, []
        self.sch = Scheduler(self.run_once, interval=300, settle=5, clock=lambda: self.now)
        self.during = None

    def run_once(self):
        self.runs.append(self.now)
        if self.during:
            f, self.during = self.during, None
            f()

    def at(self, t):
        self.now = t; self.sch.tick()

    def test_changes_settle_into_one_run(self):
        self.at(0); self.assertEqual(self.runs, [0])
        for t in (10, 12, 14):
            self.now = t; self.sch.changed()
        for t in (15, 18.9, 19, 20, 60):
            self.at(t)
        self.assertEqual(self.runs, [0, 19])

    def test_constant_changes_still_sync(self):
        self.at(0)
        for t in range(1, 100):
            self.now = t; self.sch.changed(); self.sch.tick()
        self.assertGreaterEqual(len(self.runs), 2)

    def test_change_during_run_queues_one_more(self):
        self.at(0)
        self.now = 10; self.sch.changed()
        self.during = lambda: (self.sch.changed(), self.sch.changed())
        for t in (15, 16, 20, 21, 30):
            self.at(t)
        self.assertEqual(self.runs, [0, 15, 20])

    def test_interval_and_pause(self):
        self.at(0); self.at(299); self.at(300)
        self.sch.pause(); self.sch.changed(); self.at(900)
        self.assertEqual(self.runs, [0, 300])
        self.sch.resume(); self.at(901)
        self.assertEqual(self.runs, [0, 300, 901])

    def test_sync_now(self):
        self.at(0); self.now = 1; self.sch.sync_now(); self.sch.tick()
        self.assertEqual(self.runs, [0, 1])
