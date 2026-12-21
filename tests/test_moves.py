"""Two machines and one iCloud that ignores case: moving, renaming and deleting must leave no duplicates."""
import os, time
from pathlib import Path
from unittest import mock
from icloud_sync.errors import ErrorKind, RcloneError, scrub
from icloud_sync.sync import Syncer
from tests.helpers import RcloneCase

def tree(d): return {f.relative_to(d).as_posix(): f.read_text() for f in Path(d).rglob("*") if f.is_file()}
def folders(d): return {f.relative_to(d).as_posix() for f in Path(d).rglob("*") if f.is_dir()}

class MovesTest(RcloneCase):
    def setUp(self):
        super().setUp()
        self.cloud = self.tmp / "cloud"; self.cloud.mkdir()
        self.a, self.A = self.machine("one"); self.b, self.B = self.machine("two")
        for name in ("top.txt", "Docs/a.txt", "Docs/b.txt", "Docs/Deep/c.txt", "Photos/p.txt", "Photos/q.txt", "Work/w.txt", "Work/x.txt", "keep1", "keep2", "keep3", "keep4"):
            (self.a / name).parent.mkdir(parents=True, exist_ok=True); (self.a / name).write_text("text of " + name)
        for s in (self.A, self.B): self.ok(s.combine())

    def machine(self, name):
        d = self.tmp / name; d.mkdir()
        return d, Syncer(self.rc, d, f":local,case_insensitive=true:{self.cloud}", name, self.tmp / f"rec-{name}", self.tmp / f"state-{name}")

    def ok(self, r): self.assertTrue(r.ok, r.detail); return r

    def settle(self, conflicts=()):
        got = []
        for s in (self.A, self.B, self.A, self.B): got += self.ok(s.run()).conflicts
        self.assertEqual(got, list(conflicts))
        self.assertEqual(tree(self.a), tree(self.cloud)); self.assertEqual(tree(self.b), tree(self.cloud))
        self.assertEqual(folders(self.a), folders(self.cloud)); self.assertEqual(folders(self.b), folders(self.cloud))
        return tree(self.cloud)

    def expect(self, changes, conflicts=()):
        """changes: {old name: new name, or None when deleted}"""
        before = tree(self.cloud); after = self.settle(conflicts)
        for old, new in changes.items():
            text = before.pop(old)
            if new: before[new] = text
        self.assertEqual(after, before)

    def test_move_file(self): (self.a / "top.txt").rename(self.a / "Docs/top.txt"); self.expect({"top.txt": "Docs/top.txt"})
    def test_move_on_the_other_machine(self): (self.b / "top.txt").rename(self.b / "Work/top.txt"); self.expect({"top.txt": "Work/top.txt"})
    def test_rename_file(self): (self.a / "top.txt").rename(self.a / "new é.txt"); self.expect({"top.txt": "new é.txt"})
    def test_move_folder(self):
        (self.a / "Docs").rename(self.a / "Work/Docs")
        self.expect({f"Docs/{n}": f"Work/Docs/{n}" for n in ("a.txt", "b.txt", "Deep/c.txt")})
    def test_rename_folder(self):
        (self.a / "Docs").rename(self.a / "Papers"); self.expect({f"Docs/{n}": f"Papers/{n}" for n in ("a.txt", "b.txt", "Deep/c.txt")})
    def test_delete_file(self): (self.a / "Docs/a.txt").unlink(); self.expect({"Docs/a.txt": None})
    def test_delete_folder(self):
        import shutil; shutil.rmtree(self.b / "Docs"); self.expect({f"Docs/{n}": None for n in ("a.txt", "b.txt", "Deep/c.txt")})
    def test_move_onto_a_deleted_name(self):
        (self.a / "Docs/a.txt").unlink(); (self.a / "Docs/b.txt").rename(self.a / "Docs/a.txt"); after = self.settle()
        self.assertEqual(after["Docs/a.txt"], "text of Docs/b.txt"); self.assertNotIn("Docs/b.txt", after)
    def test_swap_two_names(self):
        (self.a / "keep1").rename(self.a / "t"); (self.a / "keep2").rename(self.a / "keep1"); (self.a / "t").rename(self.a / "keep2")
        after = self.settle(); self.assertEqual((after["keep1"], after["keep2"], "t" in after), ("text of keep2", "text of keep1", False))
    def test_same_move_on_both(self):
        for d in (self.a, self.b): (d / "top.txt").rename(d / "Docs/top.txt")
        self.expect({"top.txt": "Docs/top.txt"})
    def test_same_delete_on_both(self):
        for d in (self.a, self.b): (d / "top.txt").unlink()
        self.expect({"top.txt": None})
    def test_different_changes_on_each(self):
        (self.a / "top.txt").rename(self.a / "Work/top.txt"); (self.b / "Photos/p.txt").unlink(); (self.b / "Docs/a.txt").rename(self.b / "a.txt")
        self.expect({"top.txt": "Work/top.txt", "Photos/p.txt": None, "Docs/a.txt": "a.txt"})

    def test_capitals_in_a_file_name(self): (self.a / "top.txt").rename(self.a / "Top.TXT"); self.expect({"top.txt": "Top.TXT"})
    def test_capitals_in_a_folder_name(self):
        (self.a / "Docs").rename(self.a / "docs"); self.expect({f"Docs/{n}": f"docs/{n}" for n in ("a.txt", "b.txt", "Deep/c.txt")})
    def test_capitals_at_two_levels(self):
        (self.a / "Docs/Deep").rename(self.a / "Docs/deep"); (self.a / "Docs").rename(self.a / "docs"); (self.a / "docs/a.txt").rename(self.a / "docs/A.txt")
        self.expect({"Docs/a.txt": "docs/A.txt", "Docs/b.txt": "docs/b.txt", "Docs/Deep/c.txt": "docs/deep/c.txt"})
    def test_same_capitals_change_on_both(self):
        for d in (self.a, self.b): (d / "top.txt").rename(d / "TOP.txt")
        self.expect({"top.txt": "TOP.txt"})
    def test_capitals_changed_there_and_edited_here_keeps_the_edit(self):
        (self.a / "top.txt").rename(self.a / "Top.txt"); self.ok(self.A.run()); time.sleep(.02); (self.b / "top.txt").write_text("edited on two")
        for s in (self.B, self.A, self.B): self.ok(s.run())
        self.assertIn("edited on two", tree(self.cloud).values()); self.assertEqual(tree(self.a), tree(self.b)); self.assertEqual(tree(self.a), tree(self.cloud))

    def test_move_interrupted_by_a_lost_connection(self):
        (self.a / "Docs").rename(self.a / "Papers"); real = self.rc.call
        def drop(command, params, *a, **k):
            result = real(command, params, *a, **k)
            if command != "sync/bisync": return result
            for f in (self.tmp / "state-one/bisync").glob("*.lst"): f.unlink()
            raise RcloneError(ErrorKind.OFFLINE, "no such host")
        with mock.patch.object(self.rc, "call", side_effect=drop): self.assertFalse(self.A.run().ok)
        self.expect({} if "Papers/a.txt" in tree(self.cloud) else {f"Docs/{n}": f"Papers/{n}" for n in ("a.txt", "b.txt", "Deep/c.txt")})

    def test_half_downloaded_file_from_a_crash_is_not_synced(self):
        seen = []; real = self.rc.call
        def look(command, params, *a, **k):
            if command == "sync/bisync": seen.append(params["_config"]["PartialSuffix"])
            return real(command, params, *a, **k)
        with mock.patch.object(self.rc, "call", side_effect=look): self.ok(self.A.run())
        (self.a / f"movie.mov.1a2b3c4d{seen[0]}").write_text("half"); self.expect({}); self.assertEqual(len(tree(self.a)), 12)

    def test_stopping_an_upload_is_not_losing_track(self):
        raw = 'ERROR : big: Failed to copy: Post "https://cws.icloud-content.com:443/64/singleFileUpload?tk=SECRET&x=1": context canceled\nBisync aborted. Must run --resync to recover.'
        with mock.patch.object(self.rc, "call", side_effect=lambda c, p, *a, **k: (_ for _ in ()).throw(RcloneError(ErrorKind.NEEDS_RESYNC, raw)) if c == "sync/bisync" else {}): r = self.A.run()
        self.assertEqual((r.kind, "SECRET" in r.detail), (ErrorKind.OTHER, False)); self.assertNotIn("SECRET", scrub(raw)); self.assertNotIn("/64/", scrub(raw)); self.expect({})
