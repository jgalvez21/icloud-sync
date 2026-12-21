import tempfile, unittest
from pathlib import Path
from icloud_sync.auth import SignIn
from icloud_sync.errors import ErrorKind, RcloneError

class FakeRc:
    """Answers like rclone's own config questions."""
    def __init__(self, tmp):
        self.config = Path(tmp) / "c.conf"; self.calls = []; self.restarts = 0; self.lists = True
    def stop(self): self.restarts += 1
    def ask(self, state, name, help, examples=()):
        return {"State": state, "Option": {"Name": name, "Help": help,
                "Examples": [{"Value": v, "Help": h} for v, h in examples]}, "Error": "", "Result": ""}
    def call(self, command, params, timeout=300):
        self.calls.append((command, params))
        if command == "operations/list":
            if not self.lists: raise RcloneError(ErrorKind.AUTH, "trust token expired")
            return {"list": []}
        if command == "config/get":
            return {"apple_id": "me@example.com", "password": "obscured"} if self.config.exists() else {}
        if command == "config/dump": return {}
        opt = params["opt"]; state, result = opt.get("state"), opt.get("result")
        self.config.write_text("half-finished")
        if not opt.get("continue"): return self.ask("*2fa_do", "config_2fa", "enter code")
        if state == "*2fa_do" and result == "sms":
            return self.ask("*2fa_sms_select", "config_2fa_phone", "Select", [("1_sms", "•• 11"), ("2_sms", "•• 22")])
        if state == "*2fa_sms_select": return self.ask("*2fa_sms_2", "config_2fa_sms", "Enter the verification code sent to •• 22")
        if result == "000000": raise RcloneError(ErrorKind.OTHER, "validate2FACode failed")
        return {"State": "", "Option": None, "Error": "", "Result": ""}

class AuthTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup)
        self.rc = FakeRc(d.name); self.s = SignIn(self.rc, "icloud")

    def test_device_code(self):
        self.assertEqual(self.s.begin("me@example.com", "pw").kind, "code")
        self.assertEqual(self.s.answer("123456").kind, "done")

    def test_sms_with_two_phones(self):
        self.s.begin("me@example.com", "pw")
        step = self.s.answer("sms")
        self.assertEqual((step.kind, step.choices), ("choose_phone", [["1_sms", "•• 11"], ["2_sms", "•• 22"]]))
        self.assertEqual(self.s.answer("2_sms").kind, "sms_code")
        self.assertEqual(self.s.answer("123456").kind, "done")

    def test_wrong_code_can_be_tried_again(self):
        self.s.begin("me@example.com", "pw")
        step = self.s.answer("000000")
        self.assertEqual(step.kind, "error"); self.assertNotIn("000000", step.message)
        self.assertEqual(self.s.answer("123456").kind, "done")

    def test_cancelled_renewal_puts_old_settings_back(self):
        self.rc.config.write_text("old sign-in")
        self.s.begin(); self.s.cancel()
        self.assertEqual(self.rc.config.read_text(), "old sign-in"); self.assertGreater(self.rc.restarts, 0)

    def test_crash_during_renewal_is_undone_at_start(self):
        self.rc.config.write_text("old sign-in"); self.s.begin()
        SignIn(self.rc, "icloud")
        self.assertEqual(self.rc.config.read_text(), "old sign-in")

    def test_sign_in_that_cannot_list_is_not_done(self):
        self.rc.config.write_text("old sign-in"); self.rc.lists = False
        self.s.begin()
        self.assertEqual(self.s.answer("123456").kind, "failed")
        self.assertEqual(self.rc.config.read_text(), "old sign-in")

    def test_renewal_does_not_need_the_password_again(self):
        self.rc.config.write_text("old"); self.s.begin()
        command, params = [c for c in self.rc.calls if c[0].startswith("config/") and "opt" in c[1]][0]
        self.assertEqual((command, params["parameters"]), ("config/update", {}))
