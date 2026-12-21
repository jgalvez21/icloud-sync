"""Carrying on after a power cut: damaged downloads, half-written notes, and knowing it was cut off."""
import http.server, json, os, threading, time, unicodedata, urllib.parse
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

class WrongSizeTest(RcloneCase):
    """iCloud announces one size for GarageBand, Pages and similar documents and sends another."""
    def setUp(self):
        super().setUp(); self.band = unicodedata.normalize("NFD", "Ejemplo canción.band"); self.local = self.tmp / "local"; self.local.mkdir(); self.tries = 0
        self.files = files = {self.band: b"x" * 500, "Docs/Tema [2].band": b"y" * 70, "Docs/good.txt": b"good", "a.txt": b"a"}
        class Dav(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def reply(self, code, body=b"", kind="application/octet-stream"):
                self.send_response(code); self.send_header("Content-Type", kind); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
            def do_GET(self): self.reply(200, files[urllib.parse.unquote(self.path)[1:]])
            def do_PROPFIND(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0)); path = urllib.parse.unquote(self.path).strip("/"); base = path + "/" if path else ""; found = {}
                if path in files: found[path] = files[path]
                else:
                    found[base] = None
                    for name in files:
                        if name.startswith(base): first, more, _ = name[len(base):].partition("/"); found[base + first + more] = None if more else files[name]
                item = lambda n, d: f"<D:response><D:href>/{urllib.parse.quote(n)}</D:href><D:propstat><D:prop><D:getlastmodified>Tue, 14 Nov 2023 22:13:20 GMT</D:getlastmodified>" + ("<D:resourcetype><D:collection/></D:resourcetype>" if d is None else f"<D:resourcetype/><D:getcontentlength>{len(d) + 400 * n.endswith('.band')}</D:getcontentlength>") + "</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"
                self.reply(207, f'<?xml version="1.0"?><D:multistatus xmlns:D="DAV:">{"".join(item(n, d) for n, d in found.items())}</D:multistatus>'.encode(), "application/xml")
            def log_message(self, *a): pass
        web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Dav); threading.Thread(target=web.serve_forever, daemon=True).start(); self.addCleanup(web.shutdown)
        self.s = Syncer(self.rc, self.local, f":webdav,url='http://127.0.0.1:{web.server_port}/':", "laptop", self.tmp / "rec", self.tmp / "state")
        real = self.rc.call
        def call(command, params, *a, **k):
            self.tries += command == "sync/bisync"; return real(command, params, *a, **k)
        patch = mock.patch.object(self.rc, "call", side_effect=call); patch.start(); self.addCleanup(patch.stop)

    def test_is_skipped_by_its_real_name(self):
        r = self.s.combine(); self.assertTrue(r.ok, r); self.assertEqual(r.skipped, sorted([self.band, "Docs/Tema [2].band"])); self.assertLess(self.tries, 4)
        self.assertEqual(tree(self.local), {"Docs/good.txt": b"good", "a.txt": b"a"})
        self.files["Docs/later.band"] = b"z" * 90; self.files["b.txt"] = b"b"; r = self.s.run(); self.assertTrue(r.ok, r)
        self.assertEqual((len(r.skipped), (self.local / "b.txt").read_bytes(), len(tree(self.local))), (3, b"b", 3))

    def test_says_why_and_can_be_ignored_for_good(self):
        r = self.s.combine(); self.assertTrue(r.ok, r)
        why = self.s.skip_details()
        self.assertEqual(set(why), {self.band, "Docs/Tema [2].band"})
        self.assertIn("different size", why[self.band]["why"]); self.assertGreater(why[self.band]["at"], 0)
        self.s.ignore([self.band])
        self.assertEqual((self.s.skipped(), self.s.ignored_files()), (["Docs/Tema [2].band"], [self.band]))
        self.s.retry_skipped(); tries = self.tries; r = self.s.run(); self.assertTrue(r.ok, r)
        self.assertNotIn(self.band, r.skipped); self.assertFalse((self.local / self.band).exists())
        self.s.unignore([self.band]); self.assertEqual(self.s.ignored_files(), [])

    def test_wrong_name_saved_by_an_older_version(self):
        self.s.state_dir.mkdir(); self.s._save_skips({f"{self.band}.8f19edb1.icsync-part": {"at": time.time(), "seen": None, "old": False}})
        r = self.s.combine(); self.assertTrue(r.ok, r); self.assertEqual(r.skipped, sorted([self.band, "Docs/Tema [2].band"]))
