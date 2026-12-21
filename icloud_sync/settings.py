"""Settings on disk, and the key that encrypts rclone's sign-in."""
import json, secrets, threading
from pathlib import Path

class Settings:
    defaults = {"signed_in": None, "last_reminder": None, "sync_path": None, "local_path": None,
                "paused": False, "pending": None, "last_sync": None, "machine": None}

    def __init__(self, path):
        self.path, self._lock = Path(path), threading.Lock()
        try:
            self._data = {**self.defaults, **json.loads(self.path.read_text())}
        except FileNotFoundError:
            self._data = dict(self.defaults)

    def __getitem__(self, key):
        return self._data[key]

    def update(self, **changes):
        with self._lock:
            self._data.update(changes)
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            part = self.path.with_suffix(".part")
            part.write_text(json.dumps(self._data, indent=2))
            part.chmod(0o600)
            part.replace(self.path)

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
