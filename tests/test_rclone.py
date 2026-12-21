import os, signal, stat, unittest
from pathlib import Path
from icloud_sync.errors import ErrorKind, RcloneError, classify, scrub
from tests.helpers import RcloneCase

class ErrorsTest(unittest.TestCase):
    def test_classify(self):
        for text, kind in [
            ("trust token expired, please reauth", ErrorKind.AUTH),
            ('HTTP error 421 "Invalid global session"', ErrorKind.AUTH),
            ("Missing PCS cookies from the request", ErrorKind.AUTH),
            ("dial tcp: lookup setup.icloud.com: no such host", ErrorKind.OFFLINE),
            ("network is unreachable", ErrorKind.OFFLINE),
            ("Bisync aborted. Must run --resync to recover.", ErrorKind.NEEDS_RESYNC),
            ("too many deletes", ErrorKind.MASS_DELETE),
            ("empty current Path1 listing", ErrorKind.MASS_DELETE),
            ("something new", ErrorKind.OTHER)]:
            with self.subTest(text):
                self.assertEqual(classify(text), kind)

    def test_offline_wins_when_both_appear(self):
        self.assertEqual(classify("dial tcp: no such host\ntrust token expired"), ErrorKind.OFFLINE)

    def test_scrub(self):
        out = scrub('me@example.com cookies = abc123 "trust_token": "tok9" password=hunter2 file.txt')
        for secret in ("me@example.com", "abc123", "tok9", "hunter2"):
            self.assertNotIn(secret, out)
        self.assertIn("file.txt", out)

class ProcessTest(RcloneCase):
    def test_private_runtime_dir(self):
        self.rc.call("rc/noop", {})
        self.assertEqual(stat.S_IMODE(os.stat(self.tmp / "run").st_mode), 0o700)

    def test_call_returns_json(self):
        self.assertEqual(self.rc.call("rc/noop", {"a": 1}), {"a": 1})

    def test_error_kind_comes_from_log(self):
        a, b = self.tmp / "a", self.tmp / "b"
        for d in (a, b):
            d.mkdir()
            (d / "f").write_text("x")
        self.rc.call("sync/bisync", {"path1": str(a), "path2": str(b), "resync": True})
        (a / "f").unlink()
        with self.assertRaises(RcloneError) as e:
            self.rc.call("sync/bisync", {"path1": str(a), "path2": str(b), "resilient": True})
        self.assertEqual(e.exception.kind, ErrorKind.MASS_DELETE)
        self.assertTrue((b / "f").exists())

    def test_restarts_after_crash(self):
        self.rc.call("rc/noop", {})
        os.kill(self.rc.pid, signal.SIGKILL)
        self.rc._process.wait(5)
        self.assertEqual(self.rc.call("rc/noop", {"b": 2}), {"b": 2})

    def test_key_not_in_arguments(self):
        self.rc.call("rc/noop", {})
        args = Path(f"/proc/{self.rc.pid}/cmdline").read_text()
        self.assertNotIn("test-key", args)
