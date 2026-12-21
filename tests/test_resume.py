"""Carrying on after a power cut: damaged downloads, half-written notes, and knowing it was cut off."""
import json, os, time
from datetime import datetime, timezone
from unittest import mock
from icloud_sync import sync
from icloud_sync.core import Core
from icloud_sync.reminders import progress_text
from icloud_sync.settings import Settings
from icloud_sync.sync import Syncer
from tests.helpers import RcloneCase

OLD = 1_700_000_000

def tree(d): return {f.relative_to(d).as_posix(): f.read_bytes() for f in d.rglob("*") if f.is_file()}

class ResumeTest(RcloneCase):
    def setUp(self):
        super().setUp(); self.cloud, self.local = self.tmp / "cloud", self.tmp / "local"; self.cloud.mkdir(); self.local.mkdir()
        for i in range(12): self.put(self.cloud / f"f{i}", os.urandom(5000))
        self.s = self.syncer()

    def syncer(self): return Syncer(self.rc, self.local, str(self.cloud), "laptop", self.tmp / "rec", self.tmp / "state")
    def put(self, path, data, at=OLD): path.write_bytes(data); os.utime(path, (at, at))
    def cut(self, boot="another start"):
        """As if the computer lost power during a sync."""
        self.s.state_dir.mkdir(exist_ok=True); self.s._running.write_text(json.dumps({"boot": boot}))

    def test_damaged_downloads_in_first_sync(self):
        self.put(self.local / "f1", b""); self.put(self.local / "f2", (self.cloud / "f2").read_bytes()[:4096]); self.cut(); want = tree(self.cloud)
        r = self.s.combine(); self.assertTrue(r.ok, r); self.assertEqual(r.conflicts, []); self.assertEqual(tree(self.local), want); self.assertEqual(tree(self.cloud), want)

    def test_damaged_downloads_later(self):
        self.assertTrue(self.s.combine().ok); self.put(self.cloud / "f3", os.urandom(7000), OLD + 50); self.put(self.cloud / "new", os.urandom(6000)); want = tree(self.cloud)
        self.put(self.local / "f3", b"", OLD + 50); self.put(self.local / "new", b"")       # both arrived, then the power went
        self.put(self.local / "f4", b"")                                                    # recorded as synced, but its data was lost
        self.cut(); r = self.syncer().run(); self.assertTrue(r.ok, r); self.assertEqual(r.conflicts, []); self.assertEqual(tree(self.local), want); self.assertEqual(tree(self.cloud), want)

    def test_real_edits_are_not_repaired(self):
        self.assertTrue(self.s.combine().ok); (self.local / "f5").write_bytes(b"short"); (self.local / "f6").write_bytes(b""); self.cut()
        r = self.syncer().run(); self.assertTrue(r.ok, r); self.assertEqual([(self.cloud / n).read_bytes() for n in ("f5", "f6")], [b"short", b""])

    def test_same_second_edit_is_a_conflict(self):
        self.put(self.local / "f1", b"mine"); self.cut(); r = self.s.combine(); self.assertTrue(r.ok, r); self.assertEqual(r.conflicts, ["f1 (conflict from laptop)"]); self.assertEqual((self.cloud / "f1 (conflict from laptop)").read_bytes(), b"mine"); self.assertEqual(tree(self.local), tree(self.cloud))

    def test_no_extra_listing_without_a_power_cut(self):
        self.assertTrue(self.s.combine().ok); self.assertFalse(self.s._running.exists()); self.cut(sync.boot_id())
        with mock.patch("icloud_sync.sync.listing", side_effect=AssertionError("listed")): self.assertTrue(self.syncer().run().ok)

    def test_half_written_records(self):
        self.assertTrue(self.s.combine().ok); want = {**tree(self.cloud), "added": b"x"}
        for f in self.s._work.iterdir(): f.write_bytes(b"")
        self.s._good.rename(self.s.state_dir / "good.new"); (self.local / "added").write_bytes(b"x")
        r = self.syncer().run(); self.assertTrue(r.ok, r); self.assertEqual(tree(self.cloud), want)
        (self.local / "f7").unlink(); del want["f7"]; r = self.syncer().run(); self.assertTrue(r.ok, r); self.assertEqual(tree(self.cloud), want)

    def test_settings_survive(self):
        p = self.tmp / "s.json"; Settings(p).update(sync_path="Docs"); Settings(p).update(paused=True); p.write_text("")
        self.assertEqual(Settings(p)["sync_path"], "Docs"); p.write_text('{"sync'); p.with_suffix(".bak").write_text(""); self.assertIsNone(Settings(p)["sync_path"])

    def test_data_reaches_the_disk_before_the_record(self):
        order = []; keep = Syncer._keep_record
        with mock.patch("icloud_sync.sync.flush", side_effect=lambda p: order.append((str(p), self.s._good.exists()))): self.assertTrue(self.s.combine().ok)
        self.assertEqual(order[0], (str(self.local), False))

    def test_says_it_is_carrying_on(self):
        s = Settings(self.tmp / "s.json"); s.update(signed_in=datetime.now(timezone.utc).isoformat(), sync_path="", local_path=str(self.local), pending="combine"); self.cut(sync.boot_id()); seen = []
        core = Core(self.rc, s, self.tmp, base=str(self.cloud), machine="laptop", notify=lambda *a: None, online=lambda: True)
        (self.tmp / "sync").mkdir(); core.syncer._running.write_text('{"boot": "x"}')
        core.changed = lambda: seen.append(core.status()); core.tick()
        self.assertTrue(seen[0]["resumed"]); self.assertEqual(progress_text(seen[0])[0], "Picking up where it left off"); self.assertFalse(seen[-1]["resumed"]); self.assertEqual(seen[-1]["state"], "idle")
