"""How the window talks to the background service."""
import json
from gi.repository import Gio, GLib
from .service import NAME, PATH

class Service:
    def __init__(self, connection=None, name=NAME):
        self.name = name
        self.connection = connection or Gio.bus_get_sync(Gio.BusType.SESSION, None)

    def call(self, method, *args, done=None, failed=None):
        """done(result) or failed(message, kind) runs later on the main loop."""
        def reply(connection, result):
            try:
                answer = json.loads(connection.call_finish(result).unpack()[0])
            except GLib.Error:
                answer = {"error": "The iCloud Sync service isn't running.", "kind": "service"}
            if "error" in answer:
                if failed:
                    failed(answer["error"], answer["kind"])
            elif done:
                done(answer["ok"])
        self.connection.call(self.name, PATH, NAME, "Call", GLib.Variant("(ss)", (method, json.dumps(args))),
                             GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE, GLib.MAXINT32, None, reply)

    def flush(self):
        self.connection.flush_sync(None)

    def on_changed(self, callback):
        self.connection.signal_subscribe(self.name, NAME, "Changed", PATH, None, Gio.DBusSignalFlags.NONE,
                                         lambda *a: callback(json.loads(a[5].unpack()[0])))
