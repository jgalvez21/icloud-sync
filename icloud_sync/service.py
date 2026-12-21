"""The background service: runs the sync and answers the app over D-Bus."""
import json, logging, os, signal, socket, subprocess, sys, threading, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import gi
from gi.repository import Gio, GLib
from . import gaming
from .errors import RcloneError, explain, scrub

NAME = "io.github.icloudsync.Service"
PATH = "/io/github/icloudsync/Service"
XML = f"""<node><interface name="{NAME}">
<method name="Call"><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="s" direction="out"/></method>
<signal name="Changed"><arg type="s"/></signal></interface></node>"""
METHODS = {"status", "list", "peek", "fetch", "search", "recent", "conflicts", "conflict_items", "open", "save_copy", "mkdir", "upload", "move", "trash",
           "preview_sync", "setup_sync", "stop_syncing", "sync_now", "restart_sync", "pause", "resume", "decide",
           "unlock", "start_over", "begin_sign_in", "answer", "cancel_sign_in",
           "skipped_items", "ignore", "unignore", "retry", "copy", "paste"}
log = logging.getLogger("icloud-sync")

class Service:
    """Each call runs on its own thread, so a slow download never blocks browsing."""
    def __init__(self, core, connection):
        self.core, self.connection = core, connection
        self.pool = ThreadPoolExecutor(24)
        core.changed, self.listener = self.changed, None
        info = Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0]
        self._id = connection.register_object(PATH, info, self._on_call, None, None)

    def changed(self):
        GLib.idle_add(self._tell, self.core.status())

    def watch_progress(self):
        def ask():
            if self.core.update_progress():
                self.changed()
        if self.core.syncing:
            self.pool.submit(ask)
        return True

    def _tell(self, status):
        self.connection.emit_signal(None, PATH, NAME, "Changed", GLib.Variant("(s)", (json.dumps(status),)))
        if self.listener:
            self.listener(status)
        return False

    def _on_call(self, _connection, _sender, _path, _interface, _method, parameters, invocation):
        method, args = parameters.unpack()
        self.pool.submit(self._answer, method, args, invocation)

    def _answer(self, method, args, invocation):
        try:
            if method not in METHODS:
                raise ValueError("Unknown request.")
            reply = {"ok": getattr(self.core, method)(*json.loads(args))}
        except (RcloneError, OSError, ValueError) as e:
            reply = {"error": explain(e), "kind": e.kind.value if isinstance(e, RcloneError) else "other"}
        except Exception as e:
            log.error("%s failed: %s", method, type(e).__name__)
            reply = {"error": "Something went wrong. Try again.", "kind": "other"}
        text = json.dumps(reply)
        GLib.idle_add(lambda: invocation.return_value(GLib.Variant("(s)", (text,))) and False)

class Watcher:
    """Reports changes in a folder and everything under it. The 5-minute sync covers anything missed."""
    def __init__(self, changed):
        self.changed, self.monitors, self.root = changed, {}, None

    def watch(self, root):
        if root == self.root:
            return
        for monitor in self.monitors.values():
            monitor.cancel()
        self.monitors, self.root = {}, root
        if root:
            self._add(root)

    def _add(self, top):
        for folder, _, _ in os.walk(top):
            if folder in self.monitors:
                continue
            try:
                monitor = Gio.File.new_for_path(folder).monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
            except GLib.Error:
                log.warning("Can't watch every folder; relying on the regular sync")
                return
            monitor.connect("changed", self._event)
            self.monitors[folder] = monitor

    def _event(self, _monitor, file, other, event):
        kind = Gio.FileMonitorEvent
        if event in (kind.CREATED, kind.MOVED_IN, kind.RENAMED):
            path = (other if event == kind.RENAMED and other else file).get_path()
            if path and os.path.isdir(path) and not os.path.islink(path):
                self._add(path)
        elif event in (kind.DELETED, kind.MOVED_OUT):
            monitor = self.monitors.pop(file.get_path(), None)
            if monitor:
                monitor.cancel()
        if event != kind.ATTRIBUTE_CHANGED:
            self.changed()

def open_window(launcher, screen=None, token=None):
    """In a unit of its own, so restarting this service doesn't close the window. The token lets it come to the front."""
    command = [*launcher, *(["--show", screen] if screen else [])]
    extra = ["--setenv=XDG_ACTIVATION_TOKEN=" + token, "--setenv=DESKTOP_STARTUP_ID=" + token] if token else []
    try:
        subprocess.Popen(["systemd-run", "--user", "--collect", "--quiet", *extra, "--", *command])
    except OSError:
        subprocess.Popen(command, start_new_session=True)

class Notifier:
    """Desktop notifications that open the right screen when clicked."""
    BUS = ("org.freedesktop.Notifications", "/org/freedesktop/Notifications", "org.freedesktop.Notifications")

    def __init__(self, connection, launcher):
        self.connection, self.launcher, self.shown = connection, launcher, {}
        connection.signal_subscribe(self.BUS[0], self.BUS[2], "ActionInvoked", self.BUS[1], None,
                                    Gio.DBusSignalFlags.NONE, self._clicked)

    def send(self, screen, title, text):
        GLib.idle_add(self._send, screen, title, text)

    def _send(self, screen, title, text):
        hints = {"desktop-entry": GLib.Variant("s", "io.github.icloudsync.App"),
                 "urgency": GLib.Variant("y", 2 if screen == "renew" else 1)}
        old = next((i for i, s in self.shown.items() if s == screen), 0)
        args = GLib.Variant("(susssasa{sv}i)", ("iCloud Sync", old, "io.github.icloudsync.App", title,
                                                GLib.markup_escape_text(text), ["default", "Open"], hints, -1))
        try:
            reply = self.connection.call_sync(*self.BUS, "Notify", args, None, Gio.DBusCallFlags.NONE, 5000, None)
            self.shown[reply.unpack()[0]] = screen
        except GLib.Error as e:
            log.warning("Couldn't show a notification: %s", e.message)
        return False

    def _clicked(self, *args):
        screen = self.shown.pop(args[5].unpack()[0], None)
        if screen:
            open_window(self.launcher, screen)

def main():
    from .core import Core
    from .rclone import Rclone
    from .settings import Settings, config_key
    from .tray import Tray
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    config = Path(GLib.get_user_config_dir()) / "icloud-sync"
    data = Path(GLib.get_user_data_dir()) / "icloud-sync"
    data.mkdir(parents=True, exist_ok=True, mode=0o700)
    binary = os.environ.get("ICLOUD_SYNC_RCLONE", "/usr/lib/icloud-sync/rclone")
    rc = Rclone(binary, config / "rclone.conf", Path(GLib.get_user_runtime_dir()) / "icloud-sync",
                config_key(create=not (config / "rclone.conf").exists()),
                cache_dir=Path(GLib.get_user_cache_dir()) / "icloud-sync")
    connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    launcher = json.loads(os.environ.get("ICLOUD_SYNC_LAUNCHER", '["icloud-sync"]'))
    network = Gio.NetworkMonitor.get_default()
    core = Core(rc, Settings(config / "settings.json"), data, socket.gethostname().split(".")[0],
                Notifier(connection, launcher).send, network.get_network_available, get_key=config_key,
                playing=gaming.Watcher().playing)
    loop, stopping = GLib.MainLoop(), threading.Event()
    service = Service(core, connection)
    watcher = Watcher(core.scheduler.changed)

    def chosen(name, token):
        if name == "open" or name.startswith("show:"):
            open_window(launcher, name.partition(":")[2] or None, token)
        else:
            service.pool.submit(getattr(core, name))
    tray = Tray(connection, chosen)
    tray.update(core.status())
    service.listener = tray.update
    GLib.timeout_add_seconds(3, service.watch_progress)

    def follow():
        watcher.watch(core.settings["local_path"] if os.path.isdir(core.settings["local_path"] or "") else None)
        return True
    GLib.timeout_add_seconds(2, follow)
    network.connect("network-changed", lambda _m, up: up and core.sync_now())

    def work():
        while not stopping.wait(1):
            try:
                core.tick()
            except Exception as e:
                log.error("Sync worker: %s", scrub(f"{type(e).__name__}: {e}"))
                stopping.wait(30)
    worker = threading.Thread(target=work, daemon=True)
    worker.start()

    def quit_():
        stopping.set()
        loop.quit()
        return False
    for number in (signal.SIGTERM, signal.SIGINT):
        GLib.unix_signal_add(GLib.PRIORITY_HIGH, number, quit_)
    Gio.bus_own_name_on_connection(connection, NAME, Gio.BusNameOwnerFlags.DO_NOT_QUEUE, None,
                                   lambda *_: (log.error("Already running"), quit_()))
    loop.run()
    rc.stop()

if __name__ == "__main__":
    main()
