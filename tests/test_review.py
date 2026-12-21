"""One test per problem found by the independent review."""
import json, os, threading, time, unicodedata
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock
from icloud_sync.auth import SignIn
from icloud_sync.core import Core
from icloud_sync.errors import ErrorKind, RcloneError
from icloud_sync.rclone import Rclone
from icloud_sync.settings import Settings
from icloud_sync.sync import Scheduler, Syncer
from tests.helpers import BINARY, RcloneCase

def tree(d): return {f.relative_to(d).as_posix(): f.read_text() for f in Path(d).rglob("*") if f.is_file()}

class SyncerReview(RcloneCase):
    def setUp(self):
        super().setUp()
        self.a, self.b = self.tmp / "local", self.tmp / "cloud"; self.a.mkdir(); self.b.mkdir()
        self.s = self.syncer(self.a)

    def syncer(self, a, remote=None): return Syncer(self.rc, a, remote or str(self.b), "laptop", self.tmp / "rec", self.tmp / "state")
    def fill(self, n=10):
        for i in range(n): (self.b / f"f{i}").write_text(str(i))

    def hook(self, before=None, after=None):
        """Run something around each bisync."""
        real, count = self.rc.call, [0]
        def call(command, params, *a, **k):
            if command != "sync/bisync": return real(command, params, *a, **k)
            count[0] += 1
            if before: before(count[0], params)
            try: return real(command, params, *a, **k)
            finally:
                if after: after(count[0], params)
        return mock.patch.object(self.rc, "call", side_effect=call)

    def test_1_edit_in_icloud_during_first_sync_survives(self):
        (self.b / "doc").write_text("original"); os.utime(self.b / "doc", (1e9, 1e9)); (self.a / "doc").write_text("original"); os.utime(self.a / "doc", (1e9, 1e9))
        def edit(n, _):
            if n == 1: (self.b / "doc").write_text("edited on iPhone")
        with self.hook(before=edit): r = self.s.combine()
        self.assertTrue(r.ok, r.detail)
        self.assertEqual(tree(self.a)["doc"], "edited on iPhone"); self.assertEqual(tree(self.b)["doc"], "edited on iPhone")

    def test_2_failed_combine_never_uses_old_records(self):
        self.fill(); self.assertTrue(self.s.combine().ok)
        for i in range(6): (self.a / f"f{i}").unlink()
        with mock.patch.object(self.rc, "call", side_effect=RcloneError(ErrorKind.OFFLINE, "no such host")): self.s.combine()
        self.assertEqual(self.s.run().kind, ErrorKind.NEEDS_RESYNC); self.assertEqual(len(tree(self.b)), 10)
        self.assertTrue(self.s.combine().ok); self.assertEqual(len(tree(self.a)), 10)

    def test_4_names_differing_only_by_case_both_survive(self):
        self.fill(); (self.a / "a.txt").write_text("first"); self.assertTrue(self.s.combine().ok)
        time.sleep(.05); (self.a / "A.txt").write_text("second")
        r = self.s.run(); self.assertTrue(r.ok, r.detail); self.assertEqual(r.conflicts, ["A (conflict from laptop).txt"])
        for side in (self.a, self.b):
            t = tree(side); self.assertEqual((t["a.txt"], t["A (conflict from laptop).txt"]), ("first", "second"))

    def test_4_case_only_rename(self):
        self.fill(); (self.a / "Dir").mkdir(); (self.a / "Dir/x.txt").write_text("x"); (self.a / "b.txt").write_text("b"); self.assertTrue(self.s.combine().ok)
        (self.a / "b.txt").rename(self.a / "B.txt"); (self.a / "Dir").rename(self.a / "dir"); (self.a / "dir/x.txt").rename(self.a / "dir/X.txt")
        r = self.s.run(); self.assertTrue(r.ok, r.detail); self.assertEqual(r.conflicts, [])
        self.assertEqual(tree(self.a), tree(self.b)); self.assertIn("B.txt", tree(self.b)); self.assertIn("dir/X.txt", tree(self.b)); self.assertNotIn("b.txt", tree(self.b))

    def test_5_failed_download_keeps_the_good_local_copy(self):
        self.fill(); (self.b / "p.pages").write_text("v1"); self.assertTrue(self.s.combine().ok)
        (self.b / "p.pages").write_text("v2 longer"); (self.b / "p.pages").chmod(0)
        r = self.s.run(); self.assertTrue(r.ok, r.detail); self.assertEqual(r.skipped, ["p.pages"])
        self.assertEqual(tree(self.a)["p.pages"], "v1")
        (self.b / "p.pages").chmod(0o644); self.s.retry_skipped(); self.assertTrue(self.s.run().ok); self.assertEqual(tree(self.a)["p.pages"], "v2 longer")

    def test_5_stopping_mid_download_keeps_the_old_copy_and_skips_nothing(self):
        self.fill(); self.assertTrue(self.s.combine().ok); (self.b / "f0").write_text("newer")
        def cut_off(command, params, *a, **k):
            if command != "sync/bisync": return {}
            Path(params["backupDir1"]).mkdir(parents=True); (self.a / "f0").rename(Path(params["backupDir1"]) / "f0")
            raise RcloneError(ErrorKind.OTHER, "ERROR : f0: Failed to copy: context canceled")
        with mock.patch.object(self.rc, "call", side_effect=cut_off): r = self.s.run()
        self.assertEqual((r.ok, self.s.skipped(), tree(self.a)["f0"]), (False, [], "0"))
        self.assertTrue(self.s.run().ok); self.assertEqual((tree(self.a)["f0"], tree(self.b)["f0"]), ("newer", "newer"))

    def test_6_skipped_files_are_retried(self):
        self.fill(); (self.b / "bad").write_text("x"); (self.b / "bad").chmod(0)
        self.assertEqual(self.s.combine().skipped, ["bad"]); (self.b / "bad").chmod(0o644)
        self.assertEqual(self.s.run().skipped, ["bad"])
        with mock.patch("icloud_sync.sync.time.time", return_value=time.time() + 3700): self.assertEqual(self.s.run().skipped, [])
        self.assertIn("bad", tree(self.a))
        (self.a / "mine").write_text("m"); (self.a / "mine").chmod(0); self.assertEqual(self.s.run().skipped, ["mine"])
        (self.a / "mine").chmod(0o644); (self.a / "mine").write_text("changed"); self.assertEqual(self.s.run().skipped, []); self.assertEqual(tree(self.b)["mine"], "changed")

    def test_8_force_is_used_once(self):
        self.fill(); self.assertTrue(self.s.combine().ok)
        for i in range(10): (self.a / f"f{i}").write_text("edited")
        def vanish(n, _):
            if n == 1:
                for i in range(9): (self.a / f"f{i}").unlink()
        with self.hook(after=vanish): r = self.s.run()
        self.assertEqual(r.kind, ErrorKind.MASS_DELETE); self.assertEqual(len(tree(self.b)), 10)

    def test_8_force_is_dropped_after_a_bad_file(self):
        self.fill(); self.assertTrue(self.s.combine().ok)
        for i in range(7): (self.a / f"f{i}").unlink()
        (self.b / "bad").write_text("x"); (self.b / "bad").chmod(0); used = []
        with self.hook(before=lambda n, p: used.append(bool(p.get("force")))): self.s.run(allow_mass_delete=True)
        self.assertEqual(used[0], True); self.assertNotIn(True, used[1:])

    def test_9_healing_works_after_changing_folder(self):
        self.fill(); self.assertTrue(self.s.combine().ok)
        c = self.tmp / "other"; c.mkdir(); s = self.syncer(c); self.assertTrue(s.combine().ok); (self.b / "new").write_text("n")
        def drop(command, params, *a, **k):
            if command != "sync/bisync": return {}
            for f in (self.tmp / "state/bisync").glob("*.lst"): f.rename(str(f) + "-err")
            raise RcloneError(ErrorKind.OFFLINE, "no such host")
        with mock.patch.object(self.rc, "call", side_effect=drop): self.assertEqual(s.run().kind, ErrorKind.OFFLINE)
        r = s.run(); self.assertTrue(r.ok, r.detail); self.assertIn("new", tree(c))

    def test_11_leftover_lock_does_not_block(self):
        self.fill(); self.assertTrue(self.s.combine().ok); (self.b / "new").write_text("n")
        name = next((self.tmp / "state/bisync").glob("*.path1.lst")).name.removesuffix(".path1.lst")
        (self.tmp / "state/bisync" / f"{name}.lck").write_text(json.dumps({"Session": name, "PID": "1", "TimeRenewed": datetime.now(timezone.utc).isoformat(), "TimeExpires": "2099-01-01T00:00:00Z"}))
        r = self.s.run(); self.assertTrue(r.ok, r.detail); self.assertIn("new", tree(self.a))

    def test_16_email_address_in_a_bad_file_name(self):
        self.fill(); self.assertTrue(self.s.combine().ok); (self.b / "to me@example.com.txt").write_text("x"); (self.b / "to me@example.com.txt").chmod(0)
        r = self.s.run(); self.assertTrue(r.ok, r.detail); self.assertEqual(r.skipped, ["to me@example.com.txt"])

    def test_3_sign_in_is_encrypted_on_disk(self):
        self.rc.call("config/create", {"name": "x", "type": "iclouddrive", "parameters": {"apple_id": "me@example.com", "password": "hunter2", "cookies": "c00kie"},
                                       "opt": {"nonInteractive": True, "obscure": True, "all": True}})
        text = self.rc.config.read_text(); self.assertIn("RCLONE_ENCRYPT_V0:", text); self.assertNotIn("me@example.com", text); self.assertNotIn("c00kie", text)
        self.rc.stop(); again = Rclone(BINARY, self.rc.config, self.tmp / "run", "test-key", cache_dir=self.tmp / "cache"); self.addCleanup(again.stop)
        self.assertEqual(again.call("config/get", {"name": "x"})["apple_id"], "me@example.com")

class CoreReview(RcloneCase):
    def setUp(self):
        super().setUp()
        self.cloud = self.tmp / "cloud"; (self.cloud / "Work").mkdir(parents=True); self.local = self.tmp / "Work"; self.notes = []
        for i in range(20): (self.cloud / "Work" / f"f{i}").write_text(str(i))
        Settings(self.tmp / "s.json").update(signed_in=datetime.now(timezone.utc).isoformat()); self.core = self.make()

    def make(self):
        return Core(self.rc, Settings(self.tmp / "s.json"), self.tmp / "data", base=str(self.cloud), machine="laptop", notify=lambda *a: a[0] != "synced" and self.notes.append(a), online=lambda: True)

    def set_up(self):
        self.core.setup_sync("Work", str(self.local)); self.core.tick(); self.assertEqual(self.core.status()["state"], "idle", self.core.status())
    def there(self): return sum(f.is_file() for f in (self.cloud / "Work").rglob("*"))

    def test_2a_setting_up_again_then_restarting_deletes_nothing(self):
        self.set_up(); self.core.stop_syncing()
        for i in range(8): (self.local / f"f{i}").unlink()
        self.core.setup_sync("Work", str(self.local)); core = self.make(); core.tick(); core.tick()
        self.assertEqual((self.there(), len(tree(self.local)), core.status()["state"]), (20, 20, "idle"))

    def test_2b_bring_back_survives_a_restart(self):
        self.set_up()
        for i in range(14): (self.local / f"f{i}").unlink()
        self.core.sync_now(); self.core.tick(); self.assertEqual(self.core.status()["state"], "mass_delete"); self.core.decide("restore")
        with mock.patch.object(self.rc, "_call_job", side_effect=RcloneError(ErrorKind.OFFLINE, "no such host")): self.core.tick()
        core = self.make(); core.tick(); core.tick(); self.assertEqual((self.there(), len(tree(self.local))), (20, 20))

    def test_2d_sign_in_failure_keeps_the_first_sync_pending(self):
        self.core.setup_sync("Work", str(self.local))
        with mock.patch.object(self.rc, "_call_job", side_effect=RcloneError(ErrorKind.AUTH, "trust token expired")): self.core.tick()
        for _ in range(3): self.core.tick()
        self.assertEqual((self.core.status()["state"], len(tree(self.local))), ("idle", 20))

    def test_4_rename_onto_a_case_twin_is_refused(self):
        self.set_up(); (self.local / "a.txt").write_text("1"); (self.local / "A.txt").write_text("2")
        with self.assertRaises(FileExistsError): self.core.move("Work/a.txt", "Work/A.txt")
        self.assertEqual((self.local / "A.txt").read_text(), "2")
        (self.local / "A.txt").unlink(); self.core.move("Work/a.txt", "Work/A.txt"); self.assertEqual((self.local / "A.txt").read_text(), "1")

    def test_8_approved_deletion_is_asked_again_after_a_failure(self):
        self.set_up()
        for i in range(14): (self.local / f"f{i}").unlink()
        self.core.sync_now(); self.core.tick(); self.core.decide("delete")
        with mock.patch.object(self.rc, "_call_job", side_effect=RcloneError(ErrorKind.OFFLINE, "no such host")): self.core.tick()
        self.core.sync_now(); self.core.tick(); self.assertEqual((self.core.status()["state"], self.there()), ("mass_delete", 20))

    def test_8_empty_side_offers_only_bringing_back(self):
        self.set_up()
        for i in range(20): (self.local / f"f{i}").unlink()
        self.core.sync_now(); self.core.tick(); s = self.core.status(); self.assertEqual((s["state"], s["can_delete"]), ("mass_delete", False))
        with self.assertRaises(ValueError): self.core.decide("delete")
        self.core.decide("restore"); self.core.tick(); self.assertEqual(len(tree(self.local)), 20)

    def test_10_recovery_is_tried_once(self):
        self.set_up(); forget = mock.Mock(wraps=self.rc.forget_session)
        with mock.patch.object(self.rc, "forget_session", forget), mock.patch.object(self.rc, "_call_job", side_effect=RcloneError(ErrorKind.AUTH, "421")):
            for _ in range(8): self.core.sync_now(); self.core.tick()
        self.assertEqual((forget.call_count, self.core.status()["state"], [n[0] for n in self.notes]), (1, "auth", ["renew"]))

    def test_13_waiting_first_sync_shows_offline(self):
        self.core.setup_sync("Work", str(self.local))
        with mock.patch.object(self.rc, "_call_job", side_effect=RcloneError(ErrorKind.OFFLINE, "no such host")): self.core.tick()
        self.assertEqual(self.core.status()["state"], "offline")

    def test_13_pause_stops_a_running_sync(self):
        self.set_up(); started, stopped = threading.Event(), threading.Event()
        def slow(command, params, **_):
            started.set(); self.assertTrue(stopped.wait(5)); raise RcloneError(ErrorKind.OTHER, "context canceled")
        with mock.patch.object(self.rc, "_call_job", side_effect=slow), mock.patch.object(self.rc, "stop_sync", side_effect=stopped.set):
            self.core.sync_now(); t = threading.Thread(target=self.core.tick); t.start(); started.wait(5); self.core.pause(); t.join(5)
        self.assertEqual((self.core.status()["state"], self.notes), ("paused", [])); self.core.resume(); self.core.tick(); self.assertEqual(self.core.status()["state"], "idle")

    def test_real_sync_can_be_stopped_and_continues(self):
        for i in range(300): (self.cloud / "Work" / f"g{i}").write_bytes(os.urandom(200_000))
        self.core.setup_sync("Work", str(self.local)); t = threading.Thread(target=self.core.tick); t.start()
        end = time.time() + 5
        while not list(self.local.glob("g*")) and time.time() < end: time.sleep(.002)
        self.core.pause(); t.join(20); self.assertFalse(t.is_alive()); self.core.resume(); self.core.tick(); self.core.tick()
        self.assertEqual((self.there(), len(list(self.local.glob("[fg]*"))), self.core.status()["state"]), (320, 320, "idle")); self.assertEqual(self.core.status()["skipped"], [])

    def test_14_recent_reads_each_folder_once(self):
        self.set_up()
        with mock.patch("icloud_sync.core.os.scandir", wraps=os.scandir) as scan: self.assertEqual(len(self.core.recent()["items"]), 20)
        self.assertLessEqual(scan.call_count, 3)

    def test_search_keeps_hidden_folder_names(self):
        (self.cloud / ".h").mkdir(); (self.cloud / ".h/zed").write_text("z"); self.core.setup_sync("", str(self.tmp / "all")); self.core.tick()
        self.assertEqual([i["path"] for i in self.core.search("zed")["items"]], [".h/zed"])

    def test_12_locked_keyring_is_not_a_new_start(self):
        key, self.rc.config_pass = self.rc.config_pass, None; self.addCleanup(setattr, self.rc, "config_pass", key)
        self.assertEqual(self.core.status()["state"], "keyring"); self.core.tick()
        with self.assertRaises(ValueError): self.core.list("")

class OtherReview(RcloneCase):
    def test_14_interval_counts_from_the_end(self):
        now, runs = [0.0], []
        def run(): runs.append(now[0]); now[0] += 400
        s = Scheduler(run, interval=300, settle=5, clock=lambda: now[0]); s.tick(); s.tick(); self.assertEqual(runs, [0]); now[0] = 699; s.tick(); self.assertEqual(runs, [0])
        now[0] = 6400; s.tick(); self.assertEqual(len(runs), 2)

    def test_14_changes_leave_room_between_long_syncs(self):
        now, runs = [0.0], []
        def run(): runs.append(now[0]); now[0] += 80
        s = Scheduler(run, interval=300, settle=5, clock=lambda: now[0]); s.tick(); s.changed(); now[0] = 239; s.tick(); self.assertEqual(runs, [0]); now[0] = 240; s.tick(); self.assertEqual(runs, [0, 240])

    def test_15_second_attempt_keeps_the_original_sign_in(self):
        from tests.test_auth import FakeRc
        rc = FakeRc(self.tmp); rc.config.write_text("old sign-in"); s = SignIn(rc, "icloud"); s.begin(); s.begin(); s.cancel(); self.assertEqual(rc.config.read_text(), "old sign-in")
