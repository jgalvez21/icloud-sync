"""Is a game running? Then syncing waits, so it doesn't take disk, network or CPU from it."""
import time
from pathlib import Path
from gi.repository import Gio, GLib

GAMEMODE = ("com.feralinteractive.GameMode", "/com/feralinteractive/GameMode", "com.feralinteractive.GameMode")


def steam_game(proc=Path("/proc")):
    """The AppId of a game Steam is running, or None. Steam starts every game through 'reaper SteamLaunch AppId=…'."""
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            words = (entry / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue        # gone, or not ours to read
        if b"SteamLaunch" in words:
            app = next((w[6:] for w in words if w.startswith(b"AppId=")), b"")
            if app and app != b"0":
                return app.decode(errors="replace")
    return None


def _gamemode_clients():
    """How many programs asked GameMode for gaming mode (gamemoderun, Lutris, Heroic…). 0 without GameMode."""
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        reply = bus.call_sync(GAMEMODE[0], GAMEMODE[1], "org.freedesktop.DBus.Properties", "Get",
                              GLib.Variant("(ss)", (GAMEMODE[2], "ClientCount")), None,
                              Gio.DBusCallFlags.NO_AUTO_START, 500, None)
        return reply.unpack()[0]
    except GLib.Error:
        return 0


class Watcher:
    """playing() answers at most every few seconds, as it's asked about once a second during a sync."""

    def __init__(self, proc=Path("/proc"), every=5):
        self.proc, self.every, self._last, self._answer = proc, every, None, None

    def playing(self):
        """A short description of the game, or None."""
        now = time.monotonic()
        if self._last is None or now - self._last >= self.every:
            self._last = now
            app = steam_game(self.proc) if self.proc.is_dir() else None
            self._answer = f"Steam game {app}" if app else "a game" if _gamemode_clients() > 0 else None
        return self._answer
