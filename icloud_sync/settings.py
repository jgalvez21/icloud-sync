"""Settings on disk, and the key that encrypts rclone's sign-in."""
import json, secrets, threading
from pathlib import Path
from .safely import save

class Settings:
    defaults = {"signed_in": None, "last_reminder": None, "sync_path": None, "local_path": None, "selection": None,
                "paused": False, "pending": None, "last_sync": None, "machine": None}

    def __init__(self, path):
        self.path, self._lock = Path(path), threading.Lock()
        self._data = {**self.defaults, **self._read()}

    def _read(self):
        """The previous copy stands in if the file was damaged."""
        for path in (self.path, self.path.with_suffix(".bak")):
            try:
                return json.loads(path.read_text())
            except FileNotFoundError:
                return {}
            except ValueError:
                pass
        return {}

    def __getitem__(self, key):
        return self._data[key]

    def update(self, **changes):
        with self._lock:
            self._data.update(changes)
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            text = json.dumps(self._data, indent=2)
            save(self.path, text)
            save(self.path.with_suffix(".bak"), text)

def config_key(create):
    """A random key kept in the login keyring, never in a file. None if it's locked or missing and create is False."""
    import gi
    gi.require_version("Secret", "1")
    from gi.repository import GLib, Secret
    schema = Secret.Schema.new("io.github.icloudsync", Secret.SchemaFlags.NONE,
                               {"purpose": Secret.SchemaAttributeType.STRING})
    attributes = {"purpose": "rclone-config"}
    try:
        key = Secret.password_lookup_sync(schema, attributes, None)
    except GLib.Error:
        return None     # locked: never replace a key that may still be there
    if not key and create:
        key = secrets.token_urlsafe(32)
        if not Secret.password_store_sync(schema, attributes, Secret.COLLECTION_DEFAULT,
                                          "iCloud Sync sign-in key", key, None):
            raise RuntimeError("The keyring didn't save the key.")
    return key or None
