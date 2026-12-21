"""Keeping only some folders (and maybe the loose files at the top) on this computer."""
import os, unittest
from datetime import datetime, timezone
from icloud_sync import selection as sel
from icloud_sync.core import Core
from icloud_sync.settings import Settings
from tests.helpers import RcloneCase


class RulesTest(unittest.TestCase):
    def test_rules_and_questions(self):
        s = sel.tidy({"folders": ["Work", "Work/Deep", "Family/Photos", "a*b"], "files": True})
        self.assertEqual(s["folders"], ["a*b", "Family/Photos", "Work"])
        self.assertEqual(sel.rules(s), ["+ /*", "+ /a\\*b/**", "+ /Family/Photos/**", "+ /Work/**", "- **"])
        self.assertIsNone(sel.rules(None))
        self.assertTrue(sel.covers(s, "Work/Deep/x.txt", False) and sel.covers(s, "Work", True))
        self.assertTrue(sel.covers(s, "top.txt", False) and not sel.covers(s, "Pages", True))
        self.assertFalse(sel.covers(s, "Family/other.txt", False) or sel.covers(s, "Works/x", False))
        self.assertTrue(sel.partly(s, "") and sel.partly(s, "Family") and not sel.partly(s, "Work") and not sel.partly(s, "Pages"))
        self.assertFalse(sel.covers({"folders": ["Work"], "files": False}, "top.txt", False))
        self.assertEqual(sel.describe(s), "3 folders and the files at the top")
        self.assertEqual(sel.describe({"folders": ["Work"], "files": False}), "1 folder")

    def test_loose_files_of_a_folder(self):
        s = sel.tidy({"folders": ["Work/Deep/A"], "files": False, "loose": ["Work", "Work/Deep", "Work/Deep/A"]})
        self.assertEqual(s["loose"], ["Work", "Work/Deep"])         # A is kept whole already
        self.assertEqual(sel.rules(s), ["+ /Work/*", "+ /Work/Deep/*", "+ /Work/Deep/A/**", "- **"])
        self.assertTrue(sel.covers(s, "Work/plan.txt", False) and not sel.covers(s, "Work/Other", True))
        self.assertFalse(sel.covers(s, "Work/Other/x.txt", False))
        self.assertTrue(sel.partly(s, "Work") and sel.partly(s, "Work/Deep") and not sel.partly(s, "Work/Other"))


def tree(folder):
    return {str(p.relative_to(folder)): p.read_text() for p in sorted(folder.rglob("*")) if p.is_file()}


class SelectiveSyncTest(RcloneCase):
    def setUp(self):
        super().setUp()
        self.cloud, self.local = self.tmp / "cloud", self.tmp / "iCloud Drive"
        for path, text in {"top.txt": "t", "Work/w.txt": "w", "Work/Deep/d.txt": "d", "Family/f.txt": "f",
                           "Family/Photos/p.jpg": "p", "Pages/x.txt": "x"}.items():
            (self.cloud / path).parent.mkdir(parents=True, exist_ok=True); (self.cloud / path).write_text(text)
        settings = Settings(self.tmp / "s.json"); settings.update(signed_in=datetime.now(timezone.utc).isoformat())
        self.notes = []
        self.core = Core(self.rc, settings, self.tmp / "data", base=str(self.cloud), machine="laptop",
                         notify=lambda *a: self.notes.append(a), online=lambda: True)

    def choose(self, folders, files=False, free=False, loose=()):
        chosen = {"folders": folders, "files": files, "loose": list(loose)}
        self.core.preview_sync("", str(self.local), chosen)
        self.core.setup_sync("", str(self.local), chosen, free)
        self.core.tick()
        self.assertEqual(self.core.status()["state"], "idle", self.core.status())

    def test_only_what_is_chosen_comes_down_and_changes_go_both_ways(self):
        self.choose(["Work", "Family/Photos"], files=True)
        self.assertEqual(set(tree(self.local)), {"top.txt", "Work/w.txt", "Work/Deep/d.txt", "Family/Photos/p.jpg"})
        (self.local / "Work/new.txt").write_text("n"); (self.cloud / "Family/Photos/q.jpg").write_text("q")
        (self.local / "Family/elsewhere.txt").write_text("not chosen")     # outside the selection: stays put
        self.core.sync_now(); self.core.tick()
        self.assertEqual((self.cloud / "Work/new.txt").read_text(), "n"); self.assertTrue((self.local / "Family/Photos/q.jpg").exists())
        self.assertFalse((self.cloud / "Family/elsewhere.txt").exists()); self.assertTrue((self.local / "Family/elsewhere.txt").exists())
        self.assertEqual((self.cloud / "Pages/x.txt").read_text(), "x")

    def test_listing_a_partly_kept_folder_shows_all_of_icloud(self):
        self.choose(["Family/Photos"])
        top = {i["name"]: i["status"] for i in self.core.list("")["items"]}
        self.assertEqual(top, {"Family": "synced", "Pages": "cloud", "Work": "cloud", "top.txt": "cloud"})
        family = {i["name"]: i["status"] for i in self.core.list("Family")["items"]}
        self.assertEqual(family, {"Photos": "synced", "f.txt": "cloud"})
        self.assertEqual({i["name"] for i in self.core.list("Family/Photos")["items"]}, {"p.jpg"})
        self.assertEqual(self.core.status()["selection"], {"folders": ["Family/Photos"], "files": False, "loose": []})
        with self.assertRaises(ValueError):
            self.core.move("Family", "Other")       # it holds a kept folder

    def test_choosing_more_later_and_unticking_never_deletes_in_icloud(self):
        self.choose(["Work"])
        self.choose(["Work", "Pages"], files=True)
        self.assertEqual(set(tree(self.local)), {"top.txt", "Work/w.txt", "Work/Deep/d.txt", "Pages/x.txt"})
        self.choose(["Pages"])
        self.core.sync_now(); self.core.tick()
        self.assertEqual(tree(self.cloud)["Work/Deep/d.txt"], "d"); self.assertEqual(len(tree(self.cloud)), 6)
        self.assertTrue((self.local / "Work/w.txt").exists())       # not freed: still here, just not synced

    def test_freeing_space_removes_only_what_is_safely_in_icloud(self):
        self.choose(["Work", "Pages"], files=True)
        (self.local / "Work/w.txt").write_text("edited here, never uploaded")
        os.utime(self.local / "Work/w.txt", (2e9, 2e9))
        (self.local / "Work/only-here.txt").write_text("o")
        found = self.core.preview_sync("", str(self.local), {"folders": ["Pages"], "files": False})
        self.assertEqual(found["free"]["files"], 2)     # Work/Deep/d.txt and top.txt
        self.core.setup_sync("", str(self.local), {"folders": ["Pages"], "files": False}, True); self.core.tick()
        self.assertEqual(set(tree(self.local)), {"Pages/x.txt", "Work/w.txt", "Work/only-here.txt"})
        self.assertEqual(len(tree(self.cloud)), 6); self.assertEqual(tree(self.cloud)["Work/w.txt"], "w")

    def test_unticking_a_subfolder_keeps_the_rest_of_its_folder(self):
        self.choose(["Family/Photos"], loose=["Family"])
        self.assertEqual(set(tree(self.local)), {"Family/f.txt", "Family/Photos/p.jpg"})
        self.assertEqual({i["name"]: i["status"] for i in self.core.list("Family")["items"]}, {"Photos": "synced", "f.txt": "synced"})

    def test_everything_again(self):
        self.choose(["Work"])
        self.core.setup_sync("", str(self.local), None); self.core.tick()
        self.assertEqual(len(tree(self.local)), 6); self.assertIsNone(self.core.status()["selection"])


class CantSyncTest(RcloneCase):
    """The list of files that can't sync, with Try Again and Ignore, through the core."""
    def test_list_ignore_and_bring_back(self):
        cloud, local = self.tmp / "cloud", self.tmp / "Work"
        (cloud / "Work").mkdir(parents=True); (cloud / "Work/a.txt").write_text("a")
        settings = Settings(self.tmp / "s.json"); settings.update(signed_in=datetime.now(timezone.utc).isoformat())
        core = Core(self.rc, settings, self.tmp / "data", base=str(cloud), machine="laptop", notify=lambda *a: None, online=lambda: True)
        core.setup_sync("Work", str(local)); core.tick()
        core.syncer._save_skips({"bad.band": {"at": 1, "seen": None, "old": False, "why": "iCloud sends a different size"}})
        core._skipped = core.syncer.skipped()
        found = core.skipped_items()
        self.assertEqual(found["items"][0]["path"], "Work/bad.band"); self.assertEqual(found["items"][0]["folder"], "Work")
        self.assertIn("different size", found["items"][0]["why"])
        core.ignore(["Work/bad.band"])
        self.assertEqual((core.status()["skipped"], core.status()["ignored"]), ([], 1))
        self.assertEqual(core.skipped_items()["ignored"][0]["name"], "bad.band")
        core.unignore(["Work/bad.band"]); self.assertEqual(core.status()["ignored"], 0)

    def test_still_listed_and_ignorable_while_it_is_being_tried_again(self):
        cloud, local = self.tmp / "cloud", self.tmp / "Work"
        (cloud / "Work").mkdir(parents=True); (cloud / "Work/a.txt").write_text("a")
        settings = Settings(self.tmp / "s.json"); settings.update(signed_in=datetime.now(timezone.utc).isoformat())
        core = Core(self.rc, settings, self.tmp / "data", base=str(cloud), machine="laptop", notify=lambda *a: None, online=lambda: True)
        core.setup_sync("Work", str(local)); core.tick()
        core.syncer._save_skips({"bad.band": {"at": 5, "seen": None, "old": False, "why": "iCloud sends a different size"}})
        core._skipped = core.syncer.skipped(); core.skipped_items()
        core.syncer._save_skips({})         # the hourly retry takes it off the list while it runs
        item = core.skipped_items()["items"][0]
        self.assertEqual((item["path"], item["now"]), ("Work/bad.band", True)); self.assertIn("different size", item["why"])
        core.ignore(["Work/bad.band"]); self.assertEqual(core.syncer.ignored_files(), ["bad.band"])
