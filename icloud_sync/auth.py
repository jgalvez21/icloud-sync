"""Sign in to iCloud, and renew it without losing the old sign-in if that fails."""
import shutil
from dataclasses import dataclass, field
from .errors import ErrorKind, RcloneError

@dataclass(frozen=True)
class Step:
    kind: str       # code, sms_code, choose_phone, done, error (try again) or failed (start over)
    message: str = ""
    choices: list = field(default_factory=list)

_OFFLINE = "Can't reach iCloud. Check your connection and try again."

class SignIn:
    def __init__(self, rc, name):
        self.rc, self.name = rc, name
        self._backup = rc.config.with_name(rc.config.name + ".before-sign-in")
        self._state = None
        if self._backup.exists():
            self._restore()

    def begin(self, apple_id=None, password=None):
        """With no arguments, renew using the saved Apple ID and password."""
        self.rc.config.parent.mkdir(parents=True, exist_ok=True)
        if self._backup.exists():
            self._restore()     # an earlier attempt was left unfinished
        if self.rc.config.exists():
            shutil.copy2(self.rc.config, self._backup)
        else:
            self._backup.write_text("")
        opt = {"nonInteractive": True, "obscure": True}
        if apple_id:
            command = "config/create"
            params = {"type": "iclouddrive", "parameters": {"apple_id": apple_id, "password": password}}
        else:
            command, params = "config/update", {"parameters": {}}
        try:
            return self._next(self.rc.call(command, {"name": self.name, "opt": opt, **params}))
        except RcloneError as e:
            self.cancel()
            return Step("failed", _OFFLINE if e.kind is ErrorKind.OFFLINE else
                        "Apple didn't accept the sign-in. Check your Apple ID and password. If they're right, "
                        "turn on Access iCloud Data on the Web in your iPhone's iCloud settings.")

    def answer(self, text):
        if self._state is None:
            return Step("failed", "This sign-in has ended. Start again.")
        try:
            return self._next(self.rc.call("config/update", {"name": self.name, "parameters": {}, "opt": {
                "nonInteractive": True, "continue": True, "state": self._state, "result": text.strip()}}))
        except RcloneError as e:
            return Step("error", _OFFLINE if e.kind is ErrorKind.OFFLINE else
                        "Apple didn't accept that code. Check it and try again.")

    def _next(self, reply):
        self._state = reply.get("State") or None
        if self._state is None:
            return self._finish()
        option = reply.get("Option") or {}
        if reply.get("Error"):
            return Step("error", "That didn't work. Try again.")
        if option.get("Name") == "config_2fa_phone":
            return Step("choose_phone", "Choose a phone number for the code.",
                        [[e["Value"], e["Help"]] for e in option.get("Examples") or []])
        if option.get("Name") == "config_2fa_sms":
            return Step("sms_code", option.get("Help", ""))
        return Step("code", "Enter the code shown on your Apple device.")

    def _finish(self):
        """Some accounts finish signing in and are then refused, so prove it works before keeping it."""
        try:
            self.rc.forget_session() if hasattr(self.rc, "forget_session") else None
            self.rc.call("operations/list", {"fs": self.name + ":", "remote": ""})
        except RcloneError as e:
            self.cancel()
            return Step("failed", _OFFLINE if e.kind is ErrorKind.OFFLINE else
                        "Apple accepted the code but refused the new sign-in. This is a known rclone problem "
                        "with some accounts. Your previous sign-in was kept.")
        self._backup.unlink(missing_ok=True)
        return Step("done")

    def cancel(self):
        self._state = None
        if self._backup.exists():
            self._restore()

    def _restore(self):
        self.rc.stop()
        if self._backup.stat().st_size:
            self._backup.replace(self.rc.config)
        else:
            self._backup.unlink()
            self.rc.config.unlink(missing_ok=True)
