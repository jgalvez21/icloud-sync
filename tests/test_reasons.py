"""Why a file couldn't sync, in words that help, without iCloud's links: they carry access tokens."""
import tempfile, unittest
from pathlib import Path
from icloud_sync.sync import DROPPED, Syncer, _bad_reasons

LINK = "https://cws.example.com:443/123/singleFileUpload?tk=" + "SECRET" * 40

GOAWAY = ("http2: Transport: cannot retry err [http2: Transport received Server's graceful shutdown GOAWAY] "
          "after Request.Body was written; define Request.GetBody to avoid this error")


def reason(message):
    return _bad_reasons(f"2026/12/23 06:42:00 ERROR : Music/song.mp3: Failed to copy: {message}\n")["Music/song.mp3"]


class ReasonsTest(unittest.TestCase):
    def test_a_lost_connection_is_said_plainly(self):
        for cause in ("EOF", "unexpected EOF", "http2: client connection lost", "write tcp 10.0.0.2:5->17.0.0.1:443: write: broken pipe",
                      "read: connection reset by peer", "net/http: timeout awaiting response headers", "context deadline exceeded",
                      GOAWAY, "stream error: stream ID 7; INTERNAL_ERROR; received from peer",
                      "http: server closed idle connection", "use of closed network connection", "net/http: TLS handshake timeout"):
            for start in ("", "failed to upload: "):
                self.assertEqual(reason(f'{start}Post "{LINK}": {cause}'), DROPPED, cause)

    def test_another_cause_is_kept_without_the_link(self):
        self.assertEqual(reason(f'Post "{LINK}": x509: certificate has expired'), "x509: certificate has expired")
        self.assertNotIn("SECRET", reason(f"HTTP error 503 from {LINK} try later"))
        self.assertEqual(reason("unexpected EOF"), DROPPED)       # a download names no link
        self.assertEqual(reason("something odd"), "something odd")

    def test_known_reasons_stay(self):
        self.assertIn("different size", reason("corrupted on transfer: sizes differ src 1 vs dst 2"))
        self.assertEqual(reason("open /x: permission denied"), "This computer won't let the app read or write it.")
        self.assertEqual(reason("write /x: no space left on device"), "The disk is full.")

    def test_reasons_saved_by_older_versions_are_cleaned(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp); (tmp / "state").mkdir()
            s = Syncer(None, tmp, "cloud", "pc", tmp / "rec", tmp / "state")
            s._save_skips({"a": {"at": 1, "seen": None, "old": False, "why": f'Post "{LINK}'[:160]},
                           "b": {"at": 1, "seen": None, "old": False, "why": "The disk is full."},
                           "c": {"at": 1, "seen": None, "old": False, "why": GOAWAY[:160]}})
            self.assertEqual({p: d["why"] for p, d in s.skip_details().items()}, {"a": DROPPED, "b": "The disk is full.", "c": DROPPED})
