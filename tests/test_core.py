import json, time
from datetime import datetime, timedelta, timezone
from unittest import mock
from icloud_sync.core import Core
from icloud_sync.errors import ErrorKind, RcloneError
from icloud_sync.settings import Settings
from tests.helpers import RcloneCase

class CoreTest(RcloneCase):
    def setUp(self):
        super().setUp()
        self.cloud = self.tmp / "cloud"; (self.cloud / "Work").mkdir(parents=True); (self.cloud / "Other").mkdir()
        (self.cloud / "Work" / "w.txt").write_text("w"); (self.cloud / "Other" / "o.txt").write_text("o")
        self.local = self.tmp / "Work"; self.notes, self.finished = [], []
        self.settings = Settings(self.tmp / "settings.json")
        self.settings.update(signed_in=datetime.now(timezone.utc).isoformat())
        self.core = Core(self.rc, self.settings, self.tmp / "data", base=str(self.cloud), machine="laptop",
                         notify=lambda *a: (self.finished if a[0] == "synced" else self.notes).append(a), online=lambda: True)

    def setup_sync(self):
        self.core.preview_sync("Work", str(self.local)); self.core.setup_sync("Work", str(self.local))
        self.core.tick()
        self.assertEqual(self.core.status()["state"], "idle")

    def items(self, path): return {i["name"]: i["status"] for i in self.core.list(path)["items"]}

    def test_states_before_setup(self):
        self.assertEqual(self.core.status()["state"], "no_folder")
        self.settings.update(signed_in=None)
        self.assertEqual(self.core.status()["state"], "signed_out")

    def test_routing_and_status(self):
        self.setup_sync()
        self.assertEqual(self.items("")["Other"], "cloud"); self.assertEqual(self.items("")["Work"], "synced")
        self.assertEqual(self.items("Work"), {"w.txt": "synced"})
        (self.local / "new.txt").write_text("n")
        self.assertEqual(self.items("Work")["new.txt"], "waiting")
        self.assertEqual(self.core.open("Work/w.txt"), {"path": str(self.local / "w.txt"), "read_only": False})
        self.assertTrue(self.core.open("Other/o.txt")["read_only"])

    def test_actions_inside_synced_folder_are_local(self):
        self.setup_sync()
        self.core.mkdir("Work/New"); self.assertTrue((self.local / "New").is_dir())
        self.assertFalse((self.cloud / "Work" / "New").exists())
        self.core.move("Work/w.txt", "Work/New/w2.txt"); self.assertTrue((self.local / "New/w2.txt").exists())
        with self.assertRaises(FileExistsError): self.core.mkdir("Work/New")
        self.core.move("Other/o.txt", "Work/o.txt"); self.assertEqual((self.local / "o.txt").read_text(), "o")
        self.assertFalse((self.cloud / "Other" / "o.txt").exists())
        self.core.move("Work/New", "Other/New"); self.assertEqual((self.cloud / "Other/New/w2.txt").read_text(), "w")
        self.assertFalse((self.local / "New").exists())

    def test_deleting_what_is_only_in_icloud(self):
        self.setup_sync()
        (self.cloud / "Work/late.txt").write_text("l"); (self.cloud / "Work/Late").mkdir(); (self.cloud / "Work/Late/x").write_text("x")
        self.core.trash("Work/late.txt", False); self.core.trash("Work/Late", True)
        self.assertEqual([p.name for p in (self.cloud / "Work").iterdir()], ["w.txt"])
        self.assertTrue((self.local / "w.txt").exists())
        with self.assertRaises(Exception): self.core.trash("Work/nowhere.txt", False)

    def test_a_missing_synced_folder_deletes_nothing_in_icloud(self):
        self.setup_sync()
        self.local.rename(self.tmp / "unplugged")
        with self.assertRaises(ValueError): self.core.trash("Work/w.txt", False)
        self.local.mkdir()      # an unmounted disk leaves its empty folder
        with self.assertRaises(ValueError): self.core.trash("Work/w.txt", False)
        self.assertTrue((self.cloud / "Work/w.txt").exists())

    def test_paste_copies_and_moves_many_without_overwriting(self):
        self.setup_sync()
        (self.cloud / "Other/Sub").mkdir(); (self.cloud / "Other/Sub/s.txt").write_text("s")
        # copy: iCloud → synced folder (here), a folder too, and the same name twice gets "copy"
        r = self.core.paste(["Other/o.txt", "Other/Sub"], "Work", cut=False)
        self.assertEqual(r["failed"], []); self.assertEqual((self.local / "o.txt").read_text(), "o")
        self.assertEqual((self.local / "Sub/s.txt").read_text(), "s"); self.assertTrue((self.cloud / "Other/o.txt").exists())
        self.core.paste(["Work/o.txt"], "Work", cut=False); self.assertEqual((self.local / "o copy.txt").read_text(), "o")
        self.core.paste(["Work/o.txt"], "Work", cut=False); self.assertTrue((self.local / "o copy 2.txt").exists())
        # copy within iCloud, and here → iCloud
        self.core.paste(["Other/Sub"], "", cut=False); self.assertEqual((self.cloud / "Sub/s.txt").read_text(), "s")
        self.core.paste(["Work/w.txt"], "Other", cut=False); self.assertEqual((self.cloud / "Other/w.txt").read_text(), "w")
        self.assertTrue((self.local / "w.txt").exists())
        # cut: a move; pasting where it already is does nothing; a clash gets a new name, never overwrites
        r = self.core.paste(["Work/o copy.txt", "Work/o copy 2.txt"], "Other", cut=True)
        self.assertEqual(r["failed"], []); self.assertFalse((self.local / "o copy.txt").exists())
        self.assertTrue((self.cloud / "Other/o copy.txt").exists() and (self.cloud / "Other/o copy 2.txt").exists())
        self.core.paste(["Other/o.txt"], "Other", cut=True); self.assertEqual((self.cloud / "Other/o.txt").read_text(), "o")
        (self.cloud / "o.txt").write_text("different"); self.core.paste(["Other/o.txt"], "", cut=True)
        self.assertEqual(((self.cloud / "o.txt").read_text(), (self.cloud / "o copy.txt").read_text()), ("different", "o"))
        # one failure doesn't stop the rest
        r = self.core.paste(["Other/missing.txt", "Other/w.txt"], "Work/Sub", cut=False)
        self.assertEqual([f[0] for f in r["failed"]], ["missing.txt"]); self.assertTrue((self.local / "Sub/w.txt").exists())
        with self.assertRaises(ValueError): self.core.paste(["Other/Sub"], "Other/Sub", cut=False)

    def test_synced_folder_itself_is_protected(self):
        self.setup_sync()
        with self.assertRaises(ValueError): self.core.trash("Work", True)
        with self.assertRaises(ValueError): self.core.move("Work", "Elsewhere")

    def test_offline_is_quiet_and_retries(self):
        self.setup_sync()
        with mock.patch.object(self.rc, "call", side_effect=RcloneError(ErrorKind.OFFLINE, "x")):
            self.core.sync_now(); self.core.tick()
        self.assertEqual((self.core.status()["state"], self.notes), ("offline", []))
        self.assertEqual(self.items("Work"), {"w.txt": "synced"})
        self.core.sync_now(); self.core.tick(); self.assertEqual(self.core.status()["state"], "idle")

    def test_auth_failure_notifies_once_and_stops(self):
        self.setup_sync()
        with mock.patch.object(self.rc, "_call_job", side_effect=RcloneError(ErrorKind.AUTH, "x")), \
             mock.patch.object(self.rc, "_call", side_effect=RcloneError(ErrorKind.AUTH, "x")) as call:
            self.core.sync_now(); self.core.tick(); self.core.tick()
            n = call.call_count
            self.core.sync_now(); self.core.tick()
            self.assertEqual(call.call_count, n)
        self.assertEqual(self.core.status()["state"], "auth"); self.assertEqual([a[0] for a in self.notes], ["renew"])

    def test_stale_session_recovers_without_the_user(self):
        self.setup_sync()
        real = self.rc._call_job
        with mock.patch.object(self.rc, "_call_job", side_effect=[RcloneError(ErrorKind.AUTH, "421")]):
            self.core.sync_now(); self.core.tick()
        self.core.tick(); self.core.tick()
        self.assertEqual((self.core.status()["state"], self.notes), ("idle", []))

    def test_mass_delete_waits_for_choice(self):
        for i in range(5): (self.cloud / "Work" / f"f{i}").write_text("x")
        self.setup_sync()
        for i in range(5): (self.local / f"f{i}").unlink()
        self.core.sync_now(); self.core.tick()
        self.assertEqual(self.core.status()["state"], "mass_delete"); self.assertEqual(self.notes[0][0], "mass_delete")
        self.core.sync_now(); self.core.tick(); self.assertTrue((self.cloud / "Work/f0").exists())
        self.core.decide("restore"); self.core.tick()
        self.assertTrue((self.local / "f0").exists()); self.assertEqual(self.core.status()["state"], "idle")
        for i in range(5): (self.local / f"f{i}").unlink()
        self.core.sync_now(); self.core.tick(); self.core.decide("delete"); self.core.tick()
        self.assertFalse((self.cloud / "Work/f0").exists())

    def test_conflicts_are_listed_and_notified(self):
        self.setup_sync()
        (self.local / "w.txt").write_text("mine"); (self.cloud / "Work/w.txt").write_text("theirs!")
        self.core.sync_now(); self.core.tick()
        self.assertEqual(self.core.conflicts(), ["Work/w (conflict from laptop).txt"])
        self.assertEqual(self.notes[0][0], "conflicts")
        (self.local / "w (conflict from laptop).txt").unlink(); self.assertEqual(self.core.conflicts(), [])

    def test_reminder_sent_once(self):
        self.settings.update(signed_in=(datetime.now(timezone.utc) - timedelta(days=23, hours=1)).isoformat())
        self.core.tick(); self.core.tick()
        self.assertEqual([a[0] for a in self.notes], ["renew"]); self.assertIn("7 days", self.notes[0][2])

    def test_pause_survives_restart(self):
        self.setup_sync(); self.core.pause()
        again = Core(self.rc, Settings(self.tmp / "settings.json"), self.tmp / "data", base=str(self.cloud),
                     machine="laptop", notify=lambda *a: None, online=lambda: True)
        self.assertEqual(again.status()["state"], "paused")

    def test_setup_refuses_unsafe_folders(self):
        for folder in (str(self.tmp), "/", str(self.tmp / "data")):
            with self.assertRaises(ValueError): self.core.preview_sync("Work", folder)

    def test_everything_local(self):
        home = self.tmp / "iCloud"
        (self.cloud / "top.txt").write_text("t")
        home.mkdir(); (home / "mine").write_text("m")
        p = self.core.preview_sync("", str(home)); (home / "mine").unlink()
        self.assertEqual(p["upload"], ["mine"]); self.assertEqual(len(p["download"]), 3); self.assertEqual(p["download_bytes"], 3); self.assertGreater(p["free_bytes"], 0)
        self.core.setup_sync("", str(home)); self.core.tick()
        self.assertEqual(self.core.status()["state"], "idle", self.core.status())
        self.assertEqual((home / "Work/w.txt").read_text(), "w")
        self.assertEqual(self.items(""), {"Work": "synced", "Other": "synced", "top.txt": "synced"})
        self.assertEqual([i["path"] for i in self.core.list("")["items"]], ["Other", "Work", "top.txt"])
        self.assertFalse(self.core.open("Other/o.txt")["read_only"])
        self.assertIn("top.txt", [i["path"] for i in self.core.recent()["items"]])
        self.assertEqual([i["path"] for i in self.core.search("O.T")["items"]], ["Other/o.txt"])
        self.core.move("Work", "Job"); self.assertTrue((home / "Job/w.txt").exists())
        with self.assertRaises(ValueError): self.core.trash("", True)

    def test_not_enough_space(self):
        self.local.mkdir(exist_ok=True); (self.local / "mine").write_text("m")
        with mock.patch("icloud_sync.core.shutil.disk_usage", return_value=mock.Mock(free=1)):
            self.assertFalse(self.core.preview_sync("Work", str(self.local))["fits"])
            with self.assertRaises(ValueError): self.core.setup_sync("Work", str(self.local))

    def test_tells_you_when_a_sync_with_changes_finishes(self):
        self.setup_sync(); self.finished.clear()
        self.core.sync_now(); self.core.tick()       # nothing changed, but you asked
        self.assertEqual(self.finished[-1][:2], ("synced", "iCloud Drive is up to date"))
        self.finished.clear()
        self.core.scheduler.sync_now(); self.core.tick()    # a routine check that found nothing stays quiet
        self.assertEqual(self.finished, [])
        (self.cloud / "Work/new.txt").write_text("n"); (self.cloud / "Work/two.txt").write_text("2")
        self.core.scheduler.sync_now(); self.core.tick()
        self.assertEqual(self.finished[-1], ("synced", "Sync finished", "2 files copied. Everything is up to date."))
        self.finished.clear(); (self.local / "new.txt").unlink()
        self.core.scheduler.sync_now(); self.core.tick()
        self.assertEqual(self.finished[-1], ("synced", "Sync finished", "1 file deleted. Everything is up to date."))
