import os
from icloud_sync.firstsync import conflict_name, prepare, preview
from icloud_sync.sync import Syncer
from tests.helpers import RcloneCase

class FirstSyncTest(RcloneCase):
    def setUp(self):
        super().setUp()
        self.a, self.b = self.tmp / "local", self.tmp / "cloud"
        self.a.mkdir(); self.b.mkdir()

    def test_names(self):
        self.assertEqual(conflict_name("x/d.txt", "laptop", set()), "x/d (conflict from laptop).txt")
        self.assertEqual(conflict_name("d.txt", "laptop", {"d (conflict from laptop).txt"}),
                         "d (conflict from laptop 2).txt")
        self.assertEqual(conflict_name(".env", "laptop", set()), ".env (conflict from laptop)")

    def test_both_versions_survive(self):
        (self.a / "d.txt").write_text("LOCAL"); (self.b / "d.txt").write_text("REMOTE-longer")
        (self.a / "-é 🎉").write_text("only here"); (self.b / "r").write_text("only there")
        (self.a / "same").write_text("s"); (self.b / "same").write_text("s")
        for f in (self.a / "same", self.b / "same"):
            os.utime(f, (1e9, 1e9))
        p = preview(self.rc, self.a, str(self.b))
        self.assertEqual((p.only_local, p.only_remote, p.differ), (["-é 🎉"], ["r"], ["d.txt"]))
        prepare(self.rc, self.a, str(self.b), p, "laptop")
        s = Syncer(self.rc, self.a, str(self.b), "laptop", self.tmp / "rec", self.tmp / "state")
        self.assertTrue(s.resync().ok)
        want = {"d.txt": "REMOTE-longer", "d (conflict from laptop).txt": "LOCAL",
                "-é 🎉": "only here", "r": "only there", "same": "s"}
        for side in (self.a, self.b):
            self.assertEqual({f.name: f.read_text() for f in side.iterdir()}, want)
