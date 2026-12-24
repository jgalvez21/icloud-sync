"""iCloud closes connections now and then, even in the middle of an upload. The file goes up on a second try."""
import http.server, threading, time, urllib.parse
from unittest import mock
from icloud_sync.sync import DROPPED, RETRY_DROPPED, Syncer
from tests.helpers import RcloneCase


class DroppedTest(RcloneCase):
    def setUp(self):
        super().setUp()
        self.local, self.files, self.drops, self.tries = self.tmp / "local", {"a.txt": b"a", "b.txt": b"b"}, {}, 0
        self.on_put = lambda name: None
        # drops: {file: how many of the sync's tries lose the connection}
        self.local.mkdir()
        test = self

        class Cloud(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def name(self):
                return urllib.parse.unquote(self.path).strip("/")

            def reply(self, status, body=b"", kind="application/octet-stream"):
                self.send_response(status); self.send_header("Content-Type", kind)
                self.send_header("Last-Modified", "Tue, 14 Nov 2023 22:13:20 GMT")
                self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

            def do_PUT(self):
                data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if 0 < test.tries <= test.drops.get(self.name(), 0):
                    self.close_connection = True        # no answer at all
                    return
                test.files[self.name()] = data
                test.on_put(self.name())
                self.reply(201)

            def do_DELETE(self):
                test.files.pop(self.name(), None)
                self.reply(204)

            def do_GET(self):
                data = test.files[self.name()]
                if 0 < test.tries <= test.drops.get(self.name(), 0):
                    self.send_response(200); self.send_header("Content-Length", str(len(data))); self.end_headers()
                    self.wfile.write(data[:len(data) // 2])
                    self.close_connection = True
                    return
                self.reply(200, data)

            def do_PROPFIND(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                name = self.name()
                if name and name not in test.files:
                    return self.reply(404)
                found = {name: test.files[name]} if name else {"": None, **test.files}
                items = "".join(
                    f"<D:response><D:href>/{urllib.parse.quote(n)}</D:href><D:propstat><D:prop>"
                    "<D:getlastmodified>Tue, 14 Nov 2023 22:13:20 GMT</D:getlastmodified>"
                    + ("<D:resourcetype><D:collection/></D:resourcetype>" if d is None else
                       f"<D:resourcetype/><D:getcontentlength>{len(d)}</D:getcontentlength>")
                    + "</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>" for n, d in found.items())
                self.reply(207, f'<?xml version="1.0"?><D:multistatus xmlns:D="DAV:">{items}</D:multistatus>'.encode(), "application/xml")

            def log_message(self, *a):
                pass
        web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Cloud)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        self.addCleanup(web.server_close); self.addCleanup(web.shutdown)
        self.s = Syncer(self.rc, self.local, f":webdav,url='http://127.0.0.1:{web.server_port}/':", "laptop",
                        self.tmp / "rec", self.tmp / "state")
        self.assertTrue(self.s.combine().ok)
        real = self.rc.call

        def call(command, params, *a, **k):
            if command == "sync/bisync":
                self.tries += 1
                params = {**params, "_config": {**params["_config"], "LowLevelRetries": 1, "Transfers": 1}}     # rclone can't repeat iCloud's uploads
            return real(command, params, *a, **k)
        patch = mock.patch.object(self.rc, "call", side_effect=call)
        patch.start(); self.addCleanup(patch.stop)

    def test_tried_again_at_once(self):
        (self.local / "song.mp3").write_bytes(b"la" * 500); self.drops["song.mp3"] = 1
        r = self.s.run()
        self.assertTrue(r.ok, r); self.assertEqual(r.skipped, [])
        self.assertEqual(self.files["song.mp3"], b"la" * 500); self.assertEqual(self.tries, 2)

    def test_dropped_again_and_again_waits_without_stopping_the_rest(self):
        (self.local / "song.mp3").write_bytes(b"la" * 500); (self.local / "other").write_bytes(b"o"); self.drops["song.mp3"] = 99
        r = self.s.run()
        self.assertTrue(r.ok, r); self.assertEqual(r.skipped, ["song.mp3"]); self.assertEqual(self.files["other"], b"o")
        self.assertEqual(self.tries, 3); self.assertEqual(self.s.skip_details()["song.mp3"]["why"], DROPPED)
        self.assertEqual((self.local / "song.mp3").read_bytes(), b"la" * 500)
        self.drops.clear(); self.assertEqual(self.s.run().skipped, ["song.mp3"])        # not straight away
        skips = self.s._skips(); skips["song.mp3"]["at"] = time.time() - RETRY_DROPPED - 1; self.s._save_skips(skips)
        self.assertEqual(self.s.run().skipped, []); self.assertEqual(self.files["song.mp3"], b"la" * 500)

    def test_a_download_dropped_time_after_time_never_makes_a_conflict(self):
        self.files["a.txt"] = b"new " * 5000; self.drops["a.txt"] = 99
        r = self.s.run()
        self.assertTrue(r.ok, r); self.assertEqual((r.skipped, r.conflicts), (["a.txt"], []))
        self.assertEqual((self.local / "a.txt").read_bytes(), b"a")
        self.s.retry_skipped(); r = self.s.run()
        self.assertTrue(r.ok, r); self.assertEqual((r.skipped, r.conflicts), (["a.txt"], []))
        self.drops.clear(); self.s.retry_skipped(); r = self.s.run()
        self.assertTrue(r.ok, r); self.assertEqual((r.skipped, r.conflicts), ([], []))
        self.assertEqual((self.local / "a.txt").read_bytes(), b"new " * 5000)
        self.assertEqual(sorted(p.name for p in self.local.iterdir()), ["a.txt", "b.txt"])
        self.assertEqual(set(self.files), {"a.txt", "b.txt"})

    def test_deleted_here_while_syncing_is_a_deletion(self):
        (self.local / "0 first").write_bytes(b"0"); (self.local / "b.txt").write_bytes(b"edited"); (self.local / "new").write_bytes(b"n")

        def delete(name):       # the sync has listed these by now, but not copied them
            if name == "0 first":
                (self.local / "b.txt").unlink(missing_ok=True); (self.local / "new").unlink(missing_ok=True)
        self.on_put = delete
        r = self.s.run()
        self.assertTrue(r.ok, r); self.assertEqual((r.skipped, r.conflicts), ([], []))
        self.assertEqual(self.tries, 2); self.assertEqual(set(self.files), {"0 first", "a.txt"})
        self.assertTrue(self.s.run().ok)
        self.assertEqual(sorted(p.name for p in self.local.iterdir()), ["0 first", "a.txt"])

    def test_deleted_here_while_it_changed_in_icloud_keeps_icloud_version(self):
        (self.local / "0 first").write_bytes(b"0"); (self.local / "b.txt").write_bytes(b"edited")

        def delete(name):
            if name == "0 first":
                (self.local / "b.txt").unlink(missing_ok=True); self.files["b.txt"] = b"from the phone"
        self.on_put = delete
        r = self.s.run()
        self.assertTrue(r.ok, r); self.assertEqual((r.skipped, r.conflicts), ([], []))
        self.assertEqual((self.local / "b.txt").read_bytes(), b"from the phone"); self.assertEqual(self.files["b.txt"], b"from the phone")

    def test_rclone_avoids_http2(self):
        # Over HTTP/2 a server can announce that it's closing while a file is going up, and rclone can't send it again.
        self.assertIs(self.rc.call("options/get", {})["main"]["DisableHTTP2"], True)
