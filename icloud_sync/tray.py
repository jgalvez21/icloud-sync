"""The icon in the top bar. It lives in the background service, so it's there from login on."""
import logging
from pathlib import Path
from gi.repository import Gio, GLib
from .reminders import activity, ago, fraction, how_far, next_check

ITEM, ITEM_PATH = "org.kde.StatusNotifierItem", "/StatusNotifierItem"
MENU, MENU_PATH = "com.canonical.dbusmenu", "/MenuBar"
ITEM_XML = f"""<node><interface name="{ITEM}">
<property name="Category" type="s" access="read"/><property name="Id" type="s" access="read"/>
<property name="Title" type="s" access="read"/><property name="Status" type="s" access="read"/>
<property name="IconName" type="s" access="read"/><property name="IconThemePath" type="s" access="read"/>
<property name="IconAccessibleDesc" type="s" access="read"/>
<property name="Menu" type="o" access="read"/><property name="ItemIsMenu" type="b" access="read"/>
<method name="ProvideXdgActivationToken"><arg type="s" direction="in"/></method>
<signal name="NewIcon"/></interface></node>"""
MENU_XML = f"""<node><interface name="{MENU}">
<property name="Version" type="u" access="read"/><property name="Status" type="s" access="read"/>
<property name="TextDirection" type="s" access="read"/><property name="IconThemePath" type="as" access="read"/>
<method name="GetLayout"><arg type="i" direction="in"/><arg type="i" direction="in"/><arg type="as" direction="in"/>
<arg type="u" direction="out"/><arg type="(ia{{sv}}av)" direction="out"/></method>
<method name="GetGroupProperties"><arg type="ai" direction="in"/><arg type="as" direction="in"/><arg type="a(ia{{sv}})" direction="out"/></method>
<method name="GetProperty"><arg type="i" direction="in"/><arg type="s" direction="in"/><arg type="v" direction="out"/></method>
<method name="Event"><arg type="i" direction="in"/><arg type="s" direction="in"/><arg type="v" direction="in"/><arg type="u" direction="in"/></method>
<method name="EventGroup"><arg type="a(isvu)" direction="in"/><arg type="ai" direction="out"/></method>
<method name="AboutToShow"><arg type="i" direction="in"/><arg type="b" direction="out"/></method>
<method name="AboutToShowGroup"><arg type="ai" direction="in"/><arg type="ai" direction="out"/><arg type="ai" direction="out"/></method>
<signal name="LayoutUpdated"><arg type="u"/><arg type="i"/></signal></interface></node>"""

# state: (icon, what it says, a button for it, what the button does)
STATES = {
    "idle": ("cloud", None, None, None),
    "syncing": ("syncing", "Syncing…", None, None),
    "offline": ("waiting", "Offline", None, None),
    "paused": ("waiting", "Syncing is paused", "Resume syncing", "resume"),
    "gaming": ("waiting", "Paused while you play", None, None),
    "no_folder": ("cloud", "Nothing is synced yet", "Choose files", "show:setup"),
    "signed_out": ("problem", "Not signed in", None, None),
    "keyring": ("problem", "Unlock your keyring", None, None),
    "auth": ("problem", "Your iCloud sign-in has ended", "Sign in again", "show:renew"),
    "mass_delete": ("problem", "Syncing needs your decision", "Review", "show:mass_delete"),
    "needs_resync": ("problem", "Syncing needs your decision", "Review", "show:needs_resync"),
    "error": ("problem", "Syncing isn't working", None, None),
}
RUNNING = ("idle", "syncing", "offline", "error")
log = logging.getLogger("icloud-sync")


class Tray:
    def __init__(self, connection, act, watcher="org.kde.StatusNotifierWatcher"):
        """act(name, activation token) carries out a menu choice."""
        self.connection, self.act, self.watcher = connection, act, watcher
        self.status, self.token, self.revision = {"state": "idle", "days_left": None, "last_sync": None}, None, 1
        self._objects = [
            connection.register_object(path, Gio.DBusNodeInfo.new_for_xml(xml).interfaces[0], called, read, None)
            for path, xml, called, read in ((ITEM_PATH, ITEM_XML, self._item_called, self._item_property),
                                            (MENU_PATH, MENU_XML, self._menu_called, self._menu_property))]
        # Also runs again whenever the top bar restarts.
        self._watch = Gio.bus_watch_name_on_connection(connection, watcher, Gio.BusNameWatcherFlags.NONE, self._register, None)

    def stop(self):
        Gio.bus_unwatch_name(self._watch)
        for number in self._objects:
            self.connection.unregister_object(number)

    def _register(self, connection, name, _owner):
        def registered(connection, result):
            try:
                connection.call_finish(result)
            except GLib.Error as e:
                log.warning("Couldn't show the top-bar icon: %s", e.message)
        connection.call(name, "/StatusNotifierWatcher", "org.kde.StatusNotifierWatcher", "RegisterStatusNotifierItem",
                        GLib.Variant("(s)", (connection.get_unique_name(),)), None, Gio.DBusCallFlags.NONE, 5000, None, registered)

    def update(self, status):
        before, self.status = self._icon(), status
        self.revision += 1
        if self._icon() != before:
            self.connection.emit_signal(None, ITEM_PATH, ITEM, "NewIcon", None)
        self.connection.emit_signal(None, MENU_PATH, MENU, "LayoutUpdated", GLib.Variant("(ui)", (self.revision, 0)))

    def _icon(self):
        done = fraction(self.status) if self.status["state"] == "syncing" else None
        return f"ics-{STATES[self.status['state']][0]}-symbolic" if done is None else f"ics-progress-{int(done * 8)}-symbolic"

    def _says(self):
        if self.status["state"] == "syncing":
            return how_far(self.status)
        return STATES[self.status["state"]][1] or ago(self.status["last_sync"])

    def _entries(self):
        """[(label or None for a line, action or None for plain text)]"""
        state = self.status["state"]
        _, _, button, action = STATES[state]
        entries = [(self._says(), None)]
        now, act_label, act = activity(self.status)
        now = now if state in ("syncing", "offline", "error") and not now.startswith(("Looking", "Finding")) else next_check(self.status)
        if now:
            entries.append((now, None))
        if act == "restart_sync":
            button, action = "Restart syncing", act
        left = self.status["days_left"]
        if left and state != "auth":
            entries.append((f"Sign-in: {left} day{'s' if left != 1 else ''} left", None))
        entries.append((None, None))
        if button:
            entries.append((button, action))
        entries.append(("Open iCloud Sync", "open"))
        if state in RUNNING:
            entries += [("Sync now", "sync_now"), ("Pause syncing", "pause")]
        return entries

    def _menu(self):
        """{number: properties}. Numbers depend on the entry, so a late click can't hit a different one."""
        menu = {}
        for place, (label, action) in enumerate(self._entries()):
            number = 100 + ACTIONS.index(action) if action else place + 1
            menu[number] = {"type": GLib.Variant("s", "separator")} if label is None else \
                {"label": GLib.Variant("s", label.replace("_", "__")), "enabled": GLib.Variant("b", action is not None)}
        return menu

    def _item_property(self, _connection, _sender, _path, _interface, name):
        return {"Category": GLib.Variant("s", "ApplicationStatus"), "Id": GLib.Variant("s", "icloud-sync"),
                "Title": GLib.Variant("s", "iCloud Sync"), "Status": GLib.Variant("s", "Active"),
                "IconName": GLib.Variant("s", self._icon()),
                "IconThemePath": GLib.Variant("s", str(Path(__file__).parent / "ui" / "icons")),
                "IconAccessibleDesc": GLib.Variant("s", f"iCloud Sync: {self._says()}"),
                "Menu": GLib.Variant("o", MENU_PATH), "ItemIsMenu": GLib.Variant("b", True)}[name]

    def _menu_property(self, _connection, _sender, _path, _interface, name):
        return {"Version": GLib.Variant("u", 3), "Status": GLib.Variant("s", "normal"),
                "TextDirection": GLib.Variant("s", "ltr"), "IconThemePath": GLib.Variant("as", [])}[name]

    def _item_called(self, _connection, _sender, _path, _interface, _method, arguments, invocation):
        self.token = arguments.unpack()[0]
        invocation.return_value(None)

    def _menu_called(self, _connection, _sender, _path, _interface, method, arguments, invocation):
        given, menu, answer = arguments.unpack(), self._menu(), None
        if method == "GetLayout":
            children = [GLib.Variant("(ia{sv}av)", (n, p, [])) for n, p in menu.items()] if given[0] == 0 else []
            top = {"children-display": GLib.Variant("s", "submenu")} if given[0] == 0 else menu.get(given[0], {})
            answer = GLib.Variant("(u(ia{sv}av))", (self.revision, (given[0], top, children)))
        elif method == "GetGroupProperties":
            answer = GLib.Variant("(a(ia{sv}))", ([(n, p) for n, p in menu.items() if not given[0] or n in given[0]],))
        elif method == "GetProperty":
            answer = GLib.Variant("(v)", (menu.get(given[0], {}).get(given[1], GLib.Variant("s", "")),))
        elif method == "AboutToShow":
            answer = GLib.Variant("(b)", (True,))     # "last synced" has moved on
        elif method == "AboutToShowGroup":
            answer = GLib.Variant("(aiai)", (given[0], []))
        elif method == "EventGroup":
            for number, event, *_ in given[0]:
                self._event(number, event)
            answer = GLib.Variant("(ai)", ([],))
        else:
            self._event(*given[:2])
        invocation.return_value(answer)

    def _event(self, number, event):
        if event == "clicked" and 100 <= number < 100 + len(ACTIONS):
            token, self.token = self.token, None
            self.act(ACTIONS[number - 100], token)


ACTIONS = ["open", "sync_now", "pause", "restart_sync", *sorted({s[3] for s in STATES.values() if s[3]})]
