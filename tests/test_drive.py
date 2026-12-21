import os, stat, unittest
from unittest import mock
from icloud_sync.drive import Drive
from icloud_sync.errors import ErrorKind, RcloneError
from tests.helpers import RcloneCase

NAME = "-a b é 🎉.txt"

class DriveTest(RcloneCase):
    def setUp(self):
        super().setUp()
        self.root = self.tmp / "cloud"
        (self.root / "Docs").mkdir(parents=True)
        (self.root / NAME).write_text("hello")
        (self.root / "Docs" / "Report.txt").write_text("r")
        self.d = Drive(self.rc, str(self.root), self.tmp / "opened")

    def names(self, path=""):
        return [i.name for i in self.d.list(path).items]

    def test_list_puts_folders_first(self):
        listing = self.d.list("")
        self.assertFalse(listing.stale)
        self.assertEqual([(i.name, i.is_dir) for i in listing.items], [("Docs", True), (NAME, False)])
        self.assertEqual(listing.items[1].size, 5)

    def test_open_copy_is_read_only_and_reused(self):
        p = self.d.open_copy(NAME)
        self.assertEqual((p.name, p.read_text()), (NAME, "hello"))
        self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o444)
        with mock.patch.object(self.rc, "call", wraps=self.rc.call) as call:
            self.assertEqual(self.d.open_copy(NAME), p)
        self.assertNotIn("operations/copyfile", [c.args[0] for c in call.call_args_list])

    def test_open_copy_refreshes_changed_file(self):
        self.d.open_copy(NAME)
        (self.root / NAME).write_text("changed text")
        self.assertEqual(self.d.open_copy(NAME).read_text(), "changed text")

    def test_upload_rename_move_and_refuse_replacing(self):
        src = self.tmp / "new.txt"; src.write_text("n")
        self.d.upload(src, "Docs")
        self.assertIn("new.txt", self.names("Docs"))
        with self.assertRaises(FileExistsError):
            self.d.upload(src, "Docs")
        with self.assertRaises(FileExistsError):
            self.d.move("Docs/new.txt", "Docs/Report.txt")
        self.assertEqual((self.root / "Docs/Report.txt").read_text(), "r")
        self.d.move("Docs/new.txt", NAME + "2")
        self.assertIn(NAME + "2", self.names())

    def test_upload_folder_and_move_folder(self):
        src = self.tmp / "Trip"; (src / "in").mkdir(parents=True); (src / "in" / "p").write_text("p")
        self.d.upload(src, "")
        self.d.move("Trip", "Docs/Trip 2")
        self.assertEqual((self.root / "Docs/Trip 2/in/p").read_text(), "p")
        self.assertNotIn("Trip", self.names())

    def test_rename_changing_only_case(self):
        self.d.move("Docs/Report.txt", "Docs/report.txt")
        self.assertEqual(self.names("Docs"), ["report.txt"])

    def test_folder_cannot_move_into_itself(self):
        with self.assertRaises(ValueError):
            self.d.move("Docs", "Docs/in/Docs")

    def test_mkdir_and_trash(self):
        self.d.mkdir("New")
        with self.assertRaises(FileExistsError):
            self.d.mkdir("New")
        self.d.trash("New", True)
        self.d.trash(NAME, False)
        self.assertEqual(self.names(), ["Docs"])

    def test_root_cannot_be_trashed(self):
        for path in ("", "/", "."):
            with self.assertRaises(ValueError):
                self.d.trash(path, True)

    def test_offline_uses_last_listing(self):
        self.d.list("")
        with mock.patch.object(self.rc, "call", side_effect=RcloneError(ErrorKind.OFFLINE, "x")):
            listing = Drive(self.rc, str(self.root), self.tmp / "opened").list("")
            self.assertTrue(listing.stale)
            self.assertEqual(len(listing.items), 2)
            with self.assertRaises(RcloneError):
                self.d.list("Never seen")

    def test_search_by_name(self):
        self.assertEqual([i.path for i in self.d.search("REPORT")], ["Docs/Report.txt"])

    def test_save_copy_is_writable(self):
        dest = self.tmp / "mine.txt"
        self.d.save_copy(NAME, dest)
        self.assertTrue(os.access(dest, os.W_OK))
        with self.assertRaises(FileExistsError):
            self.d.save_copy(NAME, dest)

    def test_cache_drops_oldest(self):
        self.d.cache_limit = 6
        a = self.d.open_copy(NAME)
        os.utime(a.parent, (1, 1))
        b = self.d.open_copy("Docs/Report.txt")
        (self.root / "big").write_text("123456")
        c = self.d.open_copy("big")
        self.assertEqual([p.exists() for p in (a, b, c)], [False, False, True])
