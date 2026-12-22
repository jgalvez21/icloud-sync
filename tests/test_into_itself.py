"""Adding the synced folder, or one of its folders, to itself must be refused before anything is written."""
from types import SimpleNamespace
from unittest import mock
from icloud_sync.core import Core
from tests.helpers import RcloneCase

class IntoItselfTest(RcloneCase):
    def setUp(self):
        super().setUp()
        self.drive = self.tmp / "home/drive"; (self.drive / "Docs/Inner").mkdir(parents=True); (self.drive / "Docs/a.txt").write_text("a")
        (self.drive / "Docs 2").mkdir(); (self.tmp / "link").symlink_to(self.drive / "Docs")
        self.core = core = SimpleNamespace(rc=self.rc, scheduler=mock.Mock(), drive=mock.Mock(),
                                           settings=dict(sync_path="", local_path=str(self.drive), selection=None))
        for name in ("_local", "_transfer", "_not_into_itself"):
            setattr(core, name, getattr(Core, name).__get__(core))

    def tree(self): return sorted(str(p.relative_to(self.drive)) for p in self.drive.rglob("*"))

    def test_refused_and_nothing_written(self):
        before = self.tree()
        for src, to in ((self.drive, "Docs"), (self.drive, ""), (self.tmp / "home", "Docs"), (self.drive / "Docs", "Docs"),
                        (self.drive / "Docs", "Docs/Inner"), (self.tmp / "link", "Docs/Inner")):
            with self.subTest(src=src.name, to=to), self.assertRaises(ValueError):
                Core.upload(self.core, str(src), to)
        self.assertEqual(self.tree(), before)

    def test_the_whole_drive_is_not_sent_to_a_cloud_only_folder(self):
        self.core.settings["selection"] = {"folders": ["Docs"], "root_files": False}
        with mock.patch.object(self.core, "_local", return_value=None), self.assertRaises(ValueError):
            Core.upload(self.core, str(self.drive), "Elsewhere")
        self.core.drive.upload.assert_not_called()

    def test_one_folder_can_still_be_copied_beside_another(self):
        Core.upload(self.core, str(self.drive / "Docs"), "Docs 2")       # "Docs 2" starts like "Docs" but isn't in it
        self.assertTrue((self.drive / "Docs 2/Docs/a.txt").exists() and (self.drive / "Docs 2/Docs/Inner").is_dir())
