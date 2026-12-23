"""The main window."""
import os
from pathlib import Path
from types import SimpleNamespace
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango
from ..selection import covers
from ..reminders import activity, ago, copying, fraction, next_check, progress_text
from .about import About
from . import dragout, opener
from .filedialogs import MoveTo, Properties
from .openwith import OpenWith
from .preview import Preview
from .progress import SyncButton
from .setup import Setup
from .signin import SignIn
from .skipped import Skipped
from .browser import Browser, drop_target, files_target, texture, wants_copy

PLACES = [("iCloud", None), ("iCloud Drive", "ics-drive-symbolic"),
          ("Synced files", "ics-syncing-symbolic"), ("Activity", None),
          ("Recent changes", "ics-recent-symbolic"), ("Conflicts", "ics-conflicts-symbolic"),
          ("Can't sync", "ics-warning-symbolic")]
BUTTONS = ":minimize,maximize,close"
NEEDS_FILE = ("open", "open-with", "quick-look", "rename", "properties", "keep-here", "save-copy")   # exactly one item
NEEDS_ANY = ("move-to", "trash", "copy", "cut")                                                      # one or more
ACCELS = {"back": ["<Alt>Left", "<Ctrl>bracketleft"], "forward": ["<Alt>Right", "<Ctrl>bracketright"],
          "new-folder": ["<Ctrl><Shift>n"], "refresh": ["F5", "<Ctrl>r"], "search": ["<Ctrl>f"], "properties": ["<Ctrl>i", "<Alt>Return"],
          "view-icons": ["<Ctrl>1"], "view-list": ["<Ctrl>2"], "view-columns": ["<Ctrl>3"]}


def banner(status):
    """What to say across the top, the button's label, and the screen it opens. None when all is well."""
    detail = status["message"].splitlines()[0][:160] if status["message"] else ""
    return {
        "auth": ("Your iCloud sign-in has ended. Syncing is stopped until you sign in again.", "Sign in", "renew"),
        "no_folder": ("Nothing is kept on this computer yet.", "Choose files", "setup"),
        "mass_delete": ("More than half of your files would be deleted, so syncing stopped.", "Review", "mass_delete"),
        "needs_resync": ("Syncing lost track of changes and needs to compare both sides.", "Review", "needs_resync"),
        "offline": ("You're offline. Synced files still work and will update when you reconnect.", None, None),
        "error": (f"Syncing isn't working. {detail}".strip(), "Try again", "retry"),
        "paused": ("Syncing is paused.", "Resume", "resume"),
    }.get(status["state"])


def first_size(screens):
    """The window's size when it opens: 1000 by 640, or less so it fits the smallest screen with room for its shadow and a panel.
    A 1920-pixel-wide screen at double size only has room for 960."""
    return (min([1000] + [max(620, width - 100) for width, _ in screens]),
            min([640] + [max(420, height - 120) for _, height in screens]))


class Window(Adw.ApplicationWindow):
    def __init__(self, app, service):
        width, height = first_size([(m.get_geometry().width, m.get_geometry().height) for m in Gdk.Display.get_default().get_monitors()])
        super().__init__(application=app, title="iCloud Sync", default_width=width, default_height=height,
                         width_request=620, height_request=420)
        self.service, self.status = service, None
        self.mode, self.path = "folder", ""
        self.behind, self.ahead, self.stale, self._request = [], [], False, 0
        self._sign_in, self._uploads = None, []
        self._screen, self._banner_screen = None, None
        self.pages = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.toasts = Adw.ToastOverlay(child=self.pages)
        self.set_content(self.toasts)
        self.pages.add_named(Adw.Spinner(), "loading")
        self._build_explorer()
        self.get_clipboard().connect_object("changed", Window._clipboard_changed, self)
        self.start = Adw.ToolbarView()
        self.start.add_top_bar(Adw.HeaderBar(decoration_layout=BUTTONS, show_title=False))
        self.pages.add_named(self.start, "start")
        self._build_actions()
        service.on_changed(self._changed)
        self.reload_status()
        GLib.timeout_add_seconds(30, self._every_half_minute)

    def _every_half_minute(self):
        if self.status and self._screen is None:
            self._show_status()     # "in about 5 min" moves on
        return True

    # --- building

    def _build_explorer(self):
        split = Adw.NavigationSplitView(min_sidebar_width=190, max_sidebar_width=210)
        split.set_sidebar(Adw.NavigationPage(child=self._build_sidebar(), title="iCloud"))
        split.set_content(Adw.NavigationPage(child=self._build_main(), title="Files"))
        self.pages.add_named(split, "explorer")

    def _build_sidebar(self):
        self.places, self.rows = Gtk.ListBox(css_classes=["source-list"]), {}
        for name, icon in PLACES:
            if icon is None:
                heading = Gtk.Label(label=name, xalign=0, css_classes=["source-heading"])
                self.places.append(Gtk.ListBoxRow(child=heading, selectable=False, activatable=False))
                continue
            box = Gtk.Box(spacing=8)
            box.append(Gtk.Image(icon_name=icon))
            box.append(Gtk.Label(label=name, xalign=0, hexpand=True))
            badge = Gtk.Label(css_classes=["dim", "small"])
            box.append(badge)
            sync = SyncButton(self._sync_action) if name in ("iCloud Drive", "Synced files") else None
            if sync:
                box.append(sync)
            row = Gtk.ListBoxRow(child=box)
            row.place, row.badge, row.sync = name, badge, sync
            if name in ("iCloud Drive", "Synced files"):      # drop here to move to the top of that place
                place = (lambda: "") if name == "iCloud Drive" else (lambda: self.status["sync_path"])
                row.add_controller(drop_target(lambda place=place: place() is not None and self.status.get("local_path"),
                    lambda t, items, _x, _y, place=place: self.move_into(items.paths, place(), copy=wants_copy(t)) or True))
                row.add_controller(files_target(lambda place=place: self.status and place() is not None,
                                                lambda paths, place=place: self.upload(paths, place())))
            self.rows[name] = row
            self.places.append(row)
        self.places.connect("row-activated", lambda _l, row: self.go_place(row.place))

        self.left, self.bar = Gtk.Label(xalign=0), Gtk.ProgressBar()
        renew = Gtk.Button(label="Renew", css_classes=["flat", "accent"], halign=Gtk.Align.START)
        renew.connect("clicked", lambda _: self.show_screen("renew"))
        self.countdown = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, css_classes=["countdown"])
        for widget in (self.left, self.bar, renew):
            self.countdown.append(widget)
        scroller = Gtk.ScrolledWindow(child=self.places, hscrollbar_policy=Gtk.PolicyType.NEVER)
        side = Adw.ToolbarView(content=scroller)
        side.add_top_bar(Adw.HeaderBar(decoration_layout=":", show_title=False))
        side.add_bottom_bar(self.countdown)
        return side

    def _build_main(self):
        header = Adw.HeaderBar(decoration_layout=BUTTONS, show_title=False)
        arrows = Gtk.Box(css_classes=["capsule"], valign=Gtk.Align.CENTER)
        self.title = Gtk.Label(label="iCloud Drive", css_classes=["place"], ellipsize=Pango.EllipsizeMode.END)
        for icon, name, tip in (("ics-back-symbolic", "back", "Back"), ("ics-forward-symbolic", "forward", "Forward")):
            if name == "forward":
                arrows.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
            arrows.append(Gtk.Button(icon_name=icon, action_name="win." + name, tooltip_text=tip))
        header.pack_start(arrows)
        header.pack_start(self.title)

        menu = Gio.Menu()
        for text, action in (("New folder", "new-folder"), ("Add files", "add-files"), ("Refresh", "refresh"),
                             ("Sync now", "sync-now"), ("Pause or resume syncing", "pause"),
                             ("Change synced files", "setup"), ("Replaced and older versions", "recovered"),
                             ("About iCloud Sync", "about")):
            menu.append(text, "win." + action)
        self.search = Gtk.SearchEntry(placeholder_text="Search", width_chars=14, search_delay=400)
        self.search.connect("search-changed", self._search)
        self.search.connect("stop-search", lambda _: self.search.set_text(""))
        header.pack_end(self.search)
        more = Gtk.Box(css_classes=["capsule"], valign=Gtk.Align.CENTER)
        more.append(Gtk.MenuButton(icon_name="ics-more-symbolic", menu_model=menu, tooltip_text="More"))
        header.pack_end(more)

        self.browser = Browser(self)
        switch, self.view_buttons, first = Gtk.Box(css_classes=["capsule"], valign=Gtk.Align.CENTER), {}, None
        for icon, name, tip in (("ics-grid-symbolic", "icons", "Icons"), ("ics-list-symbolic", "list", "List"),
                                ("ics-columns-symbolic", "columns", "Columns")):
            view = Gtk.ToggleButton(icon_name=icon, tooltip_text=tip, group=first)
            first = first or view
            view.connect("toggled", self._view_chosen, name)
            switch.append(view)
            self.view_buttons[name] = view
        self.view_buttons["icons"].set_active(True)
        header.pack_end(switch)

        self.empty, self.area = Adw.StatusPage(vexpand=True), Gtk.Stack()
        for widget, name in ((self.browser, "files"), (self.empty, "empty"), (Adw.Spinner(), "loading")):
            self.area.add_named(widget, name)
        # The whole area, so an empty folder takes files too.
        self.area.add_css_class("file-area")
        self.area.add_controller(files_target(lambda: self.mode == "folder", lambda paths: self.upload(paths, self.path)))
        self.banner = Adw.Banner()
        self.banner.connect("button-clicked", lambda _: self.show_screen(self._banner_screen))
        # Shortened when there's no room, so a long file name never widens the window. In the middle, to keep the time left.
        self.count = Gtk.Label(css_classes=["dim"], ellipsize=Pango.EllipsizeMode.END)
        self.synced = Gtk.Label(css_classes=["dim"], ellipsize=Pango.EllipsizeMode.MIDDLE)
        main = Adw.ToolbarView(content=self.area)
        main.add_top_bar(header)
        main.add_top_bar(self.banner)
        self.sync_bar = Gtk.ProgressBar(css_classes=["slim"], valign=Gtk.Align.CENTER, width_request=150, visible=False)
        end = Gtk.Box(spacing=10)
        end.append(self.sync_bar)
        end.append(self.synced)
        self.crumbs = Gtk.Box(spacing=2, css_classes=["crumbs"])
        main.add_bottom_bar(self.crumbs)
        main.add_bottom_bar(Gtk.CenterBox(css_classes=["footer", "numbers"], center_widget=self.count, end_widget=end))
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._key)
        self.browser.add_controller(keys)
        # Copy and paste work wherever the keyboard is: after opening a folder it's on a button, and an empty folder has no list.
        everywhere = Gtk.EventControllerKey()
        everywhere.connect("key-pressed", lambda c, key, code, state: bool(
            state & Gdk.ModifierType.CONTROL_MASK and Gdk.keyval_to_lower(key) in (Gdk.KEY_c, Gdk.KEY_x, Gdk.KEY_v, Gdk.KEY_a)
            and main.get_mapped() and not self.get_visible_dialog() and self._key(c, key, code, state)))
        self.add_controller(everywhere)
        return main

    def _view_chosen(self, view, name):
        if view.get_active():
            self.browser.set_visible_child_name(name)
            self.selection_changed()

    def _build_actions(self):
        def on_file(run):
            def go():
                file = self.browser.selected()
                if file:
                    run(file)
            return go

        def on_files(run):
            return lambda: self.browser.chosen() and run(self.browser.chosen())
        table = {"back": self.back, "forward": self.forward, "new-folder": self.new_folder,
                 "add-files": self.add_files, "refresh": self.load, "sync-now": self.sync_now, "pause": self.pause,
                 "setup": lambda: self.show_screen("setup"), "recovered": self.open_recovered, "about": lambda: About().present(self), "search": self.search.grab_focus,
                 "open": on_file(self.open), "open-with": on_file(self.open_with), "quick-look": on_file(self.quick_look), "rename": on_file(self.rename),
                 "move-to": on_files(self.move_to), "properties": on_file(self.properties), "keep-here": on_file(self.keep_here),
                 "save-copy": on_file(self.save_copy), "trash": on_files(self.trash),
                 "copy": on_files(lambda f: self.clip_files(f, cut=False)), "cut": on_files(lambda f: self.clip_files(f, cut=True)),
                 "paste": self.paste, "select-all": self.browser.select_all}
        for name, view in self.view_buttons.items():
            table["view-" + name] = lambda view=view: view.set_active(True)
        for name, run in table.items():
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _a, _p, run=run: run())
            self.add_action(action)
        for name, keys in ACCELS.items():
            self.get_application().set_accels_for_action("win." + name, keys)
        self.selection_changed()

    def _key(self, _controller, key, _code, state):
        name = {Gdk.KEY_space: "quick-look", Gdk.KEY_F2: "rename", Gdk.KEY_Delete: "trash"}.get(key)
        if key == Gdk.KEY_BackSpace and state & Gdk.ModifierType.CONTROL_MASK:
            name = "trash"
        # Ctrl+C, X, V and A act on files only when typing isn't going on, so they still work in the search box.
        typing = isinstance(self.get_focus(), Gtk.Text)
        if state & Gdk.ModifierType.CONTROL_MASK and not typing:
            name = {Gdk.KEY_c: "copy", Gdk.KEY_x: "cut", Gdk.KEY_v: "paste", Gdk.KEY_a: "select-all"}.get(Gdk.keyval_to_lower(key), name)
            if name in ("paste", "select-all"):
                action = self.lookup_action(name)
                action.get_enabled() and action.activate(None)
                return True
        if typing and name in ("quick-look", "trash"):
            return False
        if name and self.browser.selected():
            self.lookup_action(name).activate(None)
            return True
        return False

    # --- status

    def reload_status(self):
        self.service.call("status", done=self._changed, failed=self._no_service)

    def _show_start(self, screen, widget):
        self._screen = screen
        self.start.set_content(Adw.Clamp(child=widget, maximum_size=480))
        self.pages.set_visible_child_name("start")

    def _show_explorer(self):
        self._screen = None
        self.pages.set_visible_child_name("explorer")

    def _no_service(self, message, _kind):
        page = Adw.StatusPage(icon_name="ics-warning-symbolic", title="iCloud Sync isn't running",
                              description=GLib.markup_escape_text(message))
        again = Gtk.Button(label="Try again", halign=Gtk.Align.CENTER, css_classes=["pill", "suggested-action"])
        again.connect("clicked", lambda _: self.reload_status())
        page.set_child(again)
        self._show_start("no-service", page)

    def _show_locked(self):
        if self._screen == "keyring":
            return
        page = Adw.StatusPage(icon_name="ics-key-symbolic", title="Unlock your keyring",
                              description="Your iCloud sign-in is encrypted with a key in this computer's keyring. "
                                          "Syncing is stopped until it's unlocked.")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, halign=Gtk.Align.CENTER)
        unlock = Gtk.Button(label="Unlock", css_classes=["pill", "suggested-action"])
        unlock.connect("clicked", lambda _: self.service.call("unlock", failed=self._warn))
        over = Gtk.Button(label="Start over", css_classes=["flat"])
        over.connect("clicked", lambda _: self._ask(
            "Sign in again?", "Use this only if the keyring's key is gone. The saved sign-in is removed. Your files "
            "and sync settings stay as they are.", [("over", "Sign in again", False)],
            lambda _r: self.service.call("start_over", failed=self._warn)))
        box.append(unlock)
        box.append(over)
        page.set_child(box)
        self._show_start("keyring", page)

    def leave(self):
        """Closing the window ends an unfinished sign-in, so syncing isn't left waiting for it."""
        if self._sign_in and self._sign_in.active:
            self._sign_in.stop()
            self.service.flush()

    def local_path(self, file):
        """Where a synced file is on this computer. None for one that's only in iCloud."""
        root = self.status and self.status["sync_path"]
        if root is None or not (root == "" or (file.path + "/").startswith(root + "/")):
            return None
        chosen = self.status.get("selection")
        if chosen is not None and not covers(chosen, file.path, file.is_dir):
            return None
        return str(Path(self.status["local_path"], file.path[len(root):].lstrip("/")))

    def drag_failed(self, error):
        self.toast(f"Couldn't copy what you dragged: {error.strerror or error}")

    def not_dropped(self, files):
        """A drag to another app that wasn't taken: say so if it's because the item isn't on this computer."""
        away = [f for f in files if not (self.local_path(f) and Path(self.local_path(f)).exists())]
        if away:
            self.toast(f"“{away[0].name}” is only in iCloud. Right-click it to save a copy on this computer.")

    def open_recovered(self):
        folder = self.status and self.status.get("recovered")
        if folder and Path(folder).is_dir():
            Gtk.FileLauncher.new(Gio.File.new_for_path(folder)).launch(self, None, None)
        else:
            self.toast("No files have been replaced yet. Older versions are kept for 30 days.")

    def _changed(self, status):
        before, self.status = self.status, status
        if status["state"] == "keyring":
            return self._show_locked()
        if status["state"] == "signed_out":
            if self._screen != "sign-in":
                self._sign_in = SignIn(self.service, False, self._signed_in)
                self._show_start("sign-in", self._sign_in)
            return
        if self._screen in ("sign-in", "setup"):
            return      # these pages move on by themselves when the user presses their button
        self._show_explorer()
        self._show_status()
        watched = ("last_sync", "sync_path", "state")
        if before is None or any(before[k] != status[k] for k in watched):
            self.load(quiet=before is not None)

    def _signed_in(self):
        if self.status["state"] == "no_folder":
            self._show_start("setup", Setup(self.service, self._set_up))
        else:
            self._set_up()

    def _set_up(self):
        self._show_explorer()
        self.status = None
        self.reload_status()

    def _show_status(self):
        s, left = self.status, self.status["days_left"]
        ended = s["state"] == "auth" or not left
        self.left.set_label("Sign-in ended" if ended else f"Sign-in: {left} day{'s' if left != 1 else ''} left")
        self.bar.set_fraction(1 if ended else left / 30)
        self.countdown.set_css_classes(["countdown", "ended" if ended else "soon" if left <= 7 else "fine"])
        said = banner(s)
        if said:
            text, button, self._banner_screen = said
            self.banner.set_title(text)
            self.banner.set_button_label(button)
        self.banner.set_revealed(bool(said))
        self.rows["Conflicts"].badge.set_label(str(s["conflicts"] or ""))
        self.rows["Can't sync"].badge.set_label(str(len(s["skipped"]) or ""))
        self.rows["Can't sync"].set_visible(bool(s["skipped"] or s.get("ignored")))
        self.rows["iCloud Drive"].sync.update(None if s["sync_path"] else s)
        self.rows["Synced files"].sync.update(s if s["sync_path"] else None)
        self.rows["Synced files"].set_visible(bool(s["sync_path"]))
        self._show_footer()

    def _show_footer(self):
        if not self.status:
            return
        n, s = self.browser.store.get_n_items(), self.status
        picked = len(self.browser.chosen())
        count = f"{picked} of {n} selected" if picked > 1 else f"{n} item{'' if n == 1 else 's'}"
        if self.stale:
            count += ", from your last connection"
        if s["skipped"]:
            count += f" ({len(s['skipped'])} can't sync)"
        self.count.set_label(count)
        done = fraction(s) if s["state"] == "syncing" else None
        # A routine check stays quiet down here (its details are in the sidebar panel); the bar is for copying.
        self.sync_bar.set_visible(done is not None)
        self.sync_bar.set_fraction(done or 0)
        now, _, action = activity(s)
        if s["state"] == "syncing":
            text, file = progress_text(s)[1], copying(s)
            words = now if action == "restart_sync" else "Checking for changes" if done is None \
                else f"{file}, {text}" if file else f"{text}, {now}"
        words = {"syncing": words if s["state"] == "syncing" else "", "offline": "Offline", "paused": "Paused", "gaming": "Paused while you play"}
        self.synced.set_label(words.get(s["state"]) or ago(s["last_sync"]))
        self.synced.set_tooltip_text(next_check(s) or self.synced.get_label())      # the whole text, if it was shortened

    # --- moving around

    def go_place(self, name):
        if name == "Can't sync":
            return self.show_screen("skipped")
        if name == "Synced files":
            self.go("folder", self.status["sync_path"] or "")
        else:
            self.go({"Recent changes": "recent", "Conflicts": "conflicts"}.get(name, "folder"), "")

    def go(self, mode, path, remember=True):
        if remember and (self.mode, self.path) != (mode, path):
            self.behind.append((self.mode, self.path))
            self.ahead.clear()
        self.mode, self.path = mode, path
        self.selection_changed()
        if mode != "search" and self.search.get_text():
            self.search.set_text("")
        self.load()

    def _show_crumbs(self):
        """The path along the bottom, as in Finder. Each folder in it opens with a click."""
        self.crumbs.set_visible(self.mode == "folder")
        if self.mode != "folder" or getattr(self.crumbs, "path", None) == self.path:
            return
        self.crumbs.path = self.path
        while child := self.crumbs.get_first_child():
            self.crumbs.remove(child)
        parts = self.path.split("/") if self.path else []
        for i, name in enumerate(["iCloud Drive", *parts]):
            if i:
                self.crumbs.append(Gtk.Image(icon_name="ics-forward-symbolic", pixel_size=8, css_classes=["dim"]))
            line = Gtk.Box(spacing=5)
            line.append(Gtk.Image(paintable=texture("folder"), pixel_size=14) if i else Gtk.Image(icon_name="ics-drive-symbolic", pixel_size=14))
            line.append(Gtk.Label(label=name, ellipsize=Pango.EllipsizeMode.MIDDLE))
            crumb = Gtk.Button(child=line, css_classes=["flat"])
            crumb.connect("clicked", lambda _b, path="/".join(parts[:i]): path != self.path and self.go("folder", path))
            self.crumbs.append(crumb)

    def back(self):
        if self.behind:
            self.ahead.append((self.mode, self.path))
            self.go(*self.behind.pop(), remember=False)

    def forward(self):
        if self.ahead:
            self.behind.append((self.mode, self.path))
            self.go(*self.ahead.pop(), remember=False)

    def _search(self, entry):
        text = entry.get_text().strip()
        if text and self.mode == "search":
            self.path = text
            self.load()
        elif text:
            self.go("search", text)
        elif self.mode == "search":
            self.back()

    def load(self, quiet=False):
        """Show the current place. Late answers for a place you've already left are ignored."""
        self._request += 1
        request = self._request
        titles = {"recent": "Recent changes", "conflicts": "Conflicts", "search": f"Search for “{self.path}”"}
        self.title.set_label(titles.get(self.mode) or self.path.rsplit("/")[-1] or "iCloud Drive")
        self._show_crumbs()
        place = {"recent": "Recent changes", "conflicts": "Conflicts"}.get(self.mode, "iCloud Drive")
        synced = self.status and self.status["sync_path"]
        if self.mode == "folder" and synced and (self.path + "/").startswith(synced + "/"):
            place = "Synced files"
        self.places.select_row(self.rows[place])
        self.lookup_action("back").set_enabled(bool(self.behind))
        self.lookup_action("forward").set_enabled(bool(self.ahead))
        waiting = [True]

        def spin():
            if waiting and request == self._request:
                self.area.set_visible_child_name("loading")
            return False

        def peeked(listing):
            if listing and waiting and request == self._request:
                waiting.clear()
                self._loaded(listing)

        def done(listing):
            if request == self._request:
                waiting.clear()
                self._loaded(listing)

        def failed(message, kind):
            if request == self._request:
                waiting.clear()
                self._failed(message, kind)
        if not quiet:
            GLib.timeout_add(150, spin)     # quick folders shouldn't flash a spinner
            if self.mode == "folder" and not (synced == "" or place == "Synced files"):
                self.service.call("peek", self.path, done=peeked)
        method, args = {"folder": ("list", [self.path]), "search": ("search", [self.path]),
                        "recent": ("recent", []), "conflicts": ("conflict_items", [])}[self.mode]
        self.service.call(method, *args, done=done, failed=failed)
        self._watch_folder()

    # --- changes made elsewhere: in the Files app, a terminal, another program

    _watched, _watch, _reload_soon = None, None, None

    def _watch_folder(self):
        """Keep an eye on the open folder on disk, so a change made in another app shows up here at once.
        Changes in iCloud show up after each check for changes, when the folder is loaded again."""
        here = None
        if self.mode == "folder":
            here = self.local_path(SimpleNamespace(path=self.path, is_dir=True))
        if here == self._watched:
            return
        if self._watch:
            self._watch.cancel()
        self._watched, self._watch = here, None
        if here and os.path.isdir(here):
            try:
                self._watch = Gio.File.new_for_path(here).monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
            except GLib.Error:
                return
            self._watch.connect("changed", self._disk_changed)

    def _disk_changed(self, _monitor, _file, _other, event):
        if event == Gio.FileMonitorEvent.ATTRIBUTE_CHANGED or self._reload_soon:
            return
        def reload():
            self._reload_soon = None
            if self.mode == "folder":
                self.load(quiet=True)
            return False
        self._reload_soon = GLib.timeout_add(400, reload)      # a burst of changes reloads once

    def _loaded(self, listing):
        self.stale = listing["stale"]
        self.browser.show_items(listing["items"], self.path if self.mode == "folder" else "", (self.mode, self.path))
        if listing["items"]:
            self.area.set_visible_child_name("files")
        else:
            self._message("ics-folder-symbolic", *{
                "search": ("No matches", "Try another name."),
                "conflicts": ("No conflicts", "Files changed in two places will show up here."),
                "recent": ("No recent changes", "Files you keep on this computer will show up here."),
                "folder": ("This folder is empty", "Drag files here to add them to iCloud.")}[self.mode])
        self._show_footer()

    def _failed(self, message, kind):
        self.browser.show_items([], "")
        icon = "ics-offline-symbolic" if kind == "offline" else "ics-warning-symbolic"
        self._message(icon, "Can't show this folder", message)

    def _message(self, icon, title, text):
        self.empty.set_icon_name(icon)
        self.empty.set_title(GLib.markup_escape_text(title))
        self.empty.set_description(GLib.markup_escape_text(text))
        self.area.set_visible_child_name("empty")

    def selection_changed(self):
        many = self.browser.chosen() if hasattr(self, "browser") else []
        chosen = many[0] if len(many) == 1 else None
        for name in NEEDS_FILE:
            action = self.lookup_action(name)
            if action:
                action.set_enabled(bool(chosen) and not (name in ("save-copy", "open-with") and chosen.is_dir))
        for name in NEEDS_ANY:
            action = self.lookup_action(name)
            if action:
                action.set_enabled(bool(many))
        if many is not None and hasattr(self, "count"):
            self._show_footer()
        paste = self.lookup_action("paste")
        if paste:
            paste.set_enabled(self._can_paste() and getattr(self, "mode", "") == "folder")

    # --- working with files

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text), timeout=4))

    def _warn(self, message, _kind=None):
        self.toast(message)

    def _do(self, method, *args, said=None):
        def done(_result):
            if said:
                self.toast(said)
            self.load(quiet=True)
        self.service.call(method, *args, done=done, failed=self._warn)

    def sync_now(self):
        self.service.call("sync_now", done=lambda _: self.toast("Checking for changes"), failed=self._warn)

    def _sync_action(self, name):
        self.service.call(name, failed=self._warn)

    def pause(self):
        self.service.call("resume" if self.status and self.status["state"] == "paused" else "pause", failed=self._warn)

    def open(self, file, choose=False):
        """In the default app for its kind, like Files. choose, or no default, asks which app."""
        if file.is_dir:
            self.go("folder", file.path)
            return
        ask = lambda path: OpenWith(path, file.name, self.toast).present(self)

        def ready(result):
            if result["read_only"]:
                self.toast("Opened a read-only copy. Use Save a copy to edit it.")
            if choose:
                ask(result["path"])
            else:
                opener.open_file(self, result["path"], ask, lambda: self.toast("No app on this computer opened that file."))
        if file.data["status"] == "cloud":
            self.toast(f"Downloading {file.name}")
        self.service.call("open", file.path, done=ready, failed=self._warn)

    def open_with(self, file):
        if not file.is_dir:
            self.open(file, choose=True)

    def quick_look(self, file):
        Preview(self, self.service, file, self.open).present()

    def _ask_name(self, title, name, accept, done):
        entry = Gtk.Entry(text=name, activates_default=True)
        dialog = Adw.AlertDialog(heading=title, extra_child=entry, close_response="cancel")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("ok", accept)
        dialog.set_default_response("ok")
        dialog.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)

        def check(*_):
            text = entry.get_text().strip()
            dialog.set_response_enabled("ok", bool(text) and "/" not in text and text not in (".", ".."))
        entry.connect("changed", check)
        check()
        dialog.connect("response", lambda _d, r: done(entry.get_text().strip()) if r == "ok" else None)
        dialog.present(self)
        entry.grab_focus()
        stem = name.rfind(".")
        entry.select_region(0, stem if stem > 0 else -1)

    def _here(self):
        return self.path if self.mode == "folder" else ""

    def new_folder(self):
        folder = self._here()
        self._ask_name("New folder", "Untitled folder", "Create",
                       lambda name: self._do("mkdir", f"{folder}/{name}".lstrip("/")))

    def rename(self, file):
        folder = file.path.rpartition("/")[0]
        self._ask_name("Rename", file.name, "Rename",
                       lambda name: self._do("move", file.path, f"{folder}/{name}".lstrip("/")))

    def move_into(self, paths, folder, copy=False):
        """Move (or copy) items into folder. Never a folder into itself, and nothing is replaced:
        a name that's taken gets "copy" added."""
        if isinstance(paths, str):
            paths = [paths]
        inside = lambda p: folder == p or folder.startswith(p + "/")
        if any(inside(p) for p in paths):
            return self.toast("A folder can't go inside itself.")
        if not copy:
            paths = [p for p in paths if p.rpartition("/")[0] != folder]
        if not paths:
            return
        where = folder.rpartition("/")[2] or "iCloud Drive"
        if len(paths) == 1 and not copy:
            return self._do("move", paths[0], f"{folder}/{paths[0].rpartition('/')[2]}".lstrip("/"), said=f"Moved to {where}")
        self._paste(paths, folder, cut=not copy, where=where)

    def _paste(self, paths, folder, cut, where):
        def done(result):
            count = result["done"]
            text = f"{'Moved' if cut else 'Copied'} {count} item{'s' * (count != 1)} to {where}"
            if result["failed"]:
                name, why = result["failed"][0]
                more = len(result["failed"]) - 1
                text = f"{text}. “{name}”{f' and {more} more' if more else ''} couldn't be {'moved' if cut else 'copied'}: {why}"
            self.toast(text)
            self.load(quiet=True)
        self.toast(f"{'Moving' if cut else 'Copying'} {len(paths)} item{'s' * (len(paths) != 1)}…")
        self.service.call("paste", paths, folder, cut, done=done, failed=self._warn)

    # --- copy, cut and paste, also to and from other apps

    clip = None     # ([paths], cut), while what was copied here is still the last thing copied anywhere

    def _clipboard_changed(self, *_):
        if not self.get_clipboard().is_local():
            self.clip = None
        self.selection_changed()

    def _can_paste(self):
        return bool(self.clip) or self._files_copied_elsewhere()

    def _files_copied_elsewhere(self):
        clipboard = self.get_clipboard()
        return not clipboard.is_local() and clipboard.get_formats().union_deserialize_gtypes().contain_gtype(Gdk.FileList)

    def clip_files(self, files, cut):
        content, _ = dragout.provider(files, self.local_path, self.drag_failed)
        moving = cut and dragout.movable([f for f in files if self._may_leave(f)], self.local_path)
        self.get_clipboard().set_content(Gdk.ContentProvider.new_union([content, moving]) if moving else content)
        self.clip = ([f.path for f in files], cut)
        count = len(files)
        what = f"“{files[0].name}”" if count == 1 else f"{count} items"
        self.toast(f"{what} ready to {'move' if cut else 'paste'}. Open a folder and press Ctrl+V.")
        self.selection_changed()

    def paste(self):
        if self.mode != "folder":
            return
        if not self.clip:
            return self._paste_from_elsewhere(self.path)
        paths, cut = self.clip
        if cut:
            self.clip = None        # a cut is pasted once, like in Finder
            self.get_clipboard().set_content(None)
            self.selection_changed()
        self.move_into(paths, self.path, copy=not cut)

    def _may_leave(self, file):
        """The synced folder, and the folders picked to be kept here, can't be moved away: that would delete them everywhere."""
        chosen = self.status.get("selection")
        return file.path not in ("", self.status["sync_path"]) and not (chosen and file.path in chosen["folders"])

    def _paste_from_elsewhere(self, folder):
        """Files copied in another app, such as Ubuntu's Files, are added here. If they were cut there, the originals
        go to the Trash once they're safely here."""
        if not self._files_copied_elsewhere():
            return
        clipboard = self.get_clipboard()
        if not clipboard.get_formats().contain_mime_type(dragout.CLIPPED):
            return self._add_copied(folder, False)

        def opened(clipboard, result):
            try:
                stream, _kind = clipboard.read_finish(result)
            except GLib.Error:
                return self._add_copied(folder, False)
            stream.read_bytes_async(16, GLib.PRIORITY_DEFAULT, None, first, None)

        def first(stream, result, _data):
            try:
                cut = dragout.was_cut(stream.read_bytes_finish(result).get_data().decode(errors="replace"))
            except GLib.Error:
                cut = False
            stream.close_async(GLib.PRIORITY_DEFAULT, None, None)
            self._add_copied(folder, cut)
        clipboard.read_async([dragout.CLIPPED], GLib.PRIORITY_DEFAULT, None, opened)

    def _add_copied(self, folder, cut):

        def read(clipboard, result):
            try:
                files = clipboard.read_value_finish(result).get_files()
            except GLib.Error as e:
                return self.toast(f"Couldn't paste: {e.message}")
            self.upload([f.get_path() for f in files], folder, cut)
            if cut:
                clipboard.set_content(None)         # a cut is pasted once
        self.get_clipboard().read_value_async(Gdk.FileList, GLib.PRIORITY_DEFAULT, None, read)

    def move_to(self, files):
        MoveTo(files, self.service, lambda folder: self.move_into([f.path for f in files], folder)).present(self)

    def properties(self, file):
        Properties(file, self.local_path(file), self.service).present(self)

    def upload(self, paths, folder, cut=False):
        """One at a time, so adding many files doesn't hold up everything else."""
        idle = not self._uploads
        self._uploads += [(path, folder, cut) for path in filter(None, paths)]
        if idle:
            self._next_upload()

    def _next_upload(self):
        if not self._uploads:
            return
        path, folder, cut = self._uploads[0]

        def finished(text):
            self.toast(text)
            self._uploads.pop(0)
            self.load(quiet=True)
            self._next_upload()

        def added(_):
            name = Path(path).name
            if not cut:
                return finished(f"Added {name}")

            def trashed(file, result):
                try:
                    file.trash_finish(result)
                    finished(f"Moved {name} here")
                except GLib.Error:
                    finished(f"Added {name}. The original couldn't be moved to the Trash, so it's still there.")
            Gio.File.new_for_path(path).trash_async(GLib.PRIORITY_DEFAULT, None, trashed)
        self.service.call("upload", path, folder, done=added,
                          failed=lambda message, _kind: finished(message))

    def add_files(self):
        folder = self._here()

        def chosen(dialog, result):
            try:
                files = dialog.open_multiple_finish(result)
            except GLib.Error:
                return
            self.upload([f.get_path() for f in files], folder)
        Gtk.FileDialog(title="Add files to iCloud").open_multiple(self, None, chosen)

    def save_copy(self, file):
        def chosen(dialog, result):
            try:
                place = dialog.save_finish(result).get_path()
            except GLib.Error:
                return
            self._do("save_copy", file.path, place, said="Copy saved")
        Gtk.FileDialog(title="Save a copy", initial_name=file.name).save(self, None, chosen)

    def trash(self, files):
        files = files if isinstance(files, list) else [files]
        title = f"Delete “{files[0].name}”?" if len(files) == 1 else f"Delete {len(files)} items?"
        self._ask(title, f"{'It' if len(files) == 1 else 'They'} will be deleted on all your devices. You can get "
                  f"{'it' if len(files) == 1 else 'them'} back from Recently Deleted on iCloud.com for 30 days.",
                  [("delete", "Delete", True)], lambda _: self._trash_each(files))

    def _trash_each(self, files):
        if not files:
            return self.load(quiet=True)
        first, rest = files[0], files[1:]
        self.service.call("trash", first.path, first.is_dir, done=lambda _: self._trash_each(rest),
                          failed=lambda m, k: (self._warn(m, k), self._trash_each(rest)))

    def _ask(self, title, text, choices, done):
        dialog = Adw.AlertDialog(heading=title, body=text, close_response="cancel")
        dialog.add_response("cancel", "Cancel")
        for key, words, destructive in choices:
            dialog.add_response(key, words)
            dialog.set_response_appearance(key, Adw.ResponseAppearance.DESTRUCTIVE if destructive
                                           else Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("cancel")
        dialog.connect("response", lambda _d, r: done(r) if r != "cancel" else None)
        dialog.present(self)

    def show_menu(self, widget, x, y):
        menu = Gio.Menu()
        chosen = self.browser.chosen()
        edit = [("Copy", "copy", "<Ctrl>c"), ("Cut", "cut", "<Ctrl>x")]
        if len(chosen) > 1 and widget is not self.browser:
            groups = [edit, [(f"Move {len(chosen)} Items to…", "move-to")], [("Move to Trash", "trash", "Delete")]]
        elif chosen and widget is not self.browser:
            groups = [[("Open", "open"), *([("Open With…", "open-with")] * (not chosen[0].is_dir)),
                       ("Quick Look", "quick-look", "space")], edit,
                      [("Rename", "rename", "F2"), ("Move to…", "move-to"), ("Save a copy", "save-copy")],
                      [*self._keep_entry(chosen[0]), ("Properties", "properties", "<Ctrl>i")], [("Move to Trash", "trash", "Delete")]]
        else:
            paste = [("Paste", "paste", "<Ctrl>v")] if self._can_paste() and self.mode == "folder" else []
            groups = [[("New folder", "new-folder"), ("Add files", "add-files")], paste,
                      [("Select All", "select-all", "<Ctrl>a"), ("Refresh", "refresh")]]
        for group in filter(None, groups):
            section = Gio.Menu()
            for text, action, *keys in group:
                item = Gio.MenuItem.new(text, "win." + action)
                if keys:        # shown in the menu; the keys themselves are handled in _key
                    item.set_attribute_value("accel", GLib.Variant("s", keys[0]))
                section.append_item(item)
            menu.append_section(None, section)
        popover = Gtk.PopoverMenu(menu_model=menu, has_arrow=False, halign=Gtk.Align.START)
        popover.set_parent(widget)
        spot = Gdk.Rectangle()
        spot.x, spot.y, spot.width, spot.height = int(x), int(y), 1, 1
        popover.set_pointing_to(spot)
        popover.connect("closed", lambda p: GLib.idle_add(p.unparent))
        popover.popup()

    # --- screens opened by a banner, menu or notification

    def _keep_entry(self, file):
        """For a folder, when only some folders are kept: offer to keep it, or to stop keeping it."""
        chosen = self.status and self.status.get("selection")
        if not file.is_dir or chosen is None:
            return []
        if file.path in chosen["folders"]:
            return [("Stop Keeping on This Computer", "keep-here")]
        return [] if covers(chosen, file.path, True) else [("Keep on This Computer", "keep-here")]

    def keep_here(self, file):
        """Opens Change synced files with this folder ticked or unticked, to show what happens first."""
        chosen = self.status.get("selection")
        if not file.is_dir or chosen is None:
            return
        folders = [f for f in chosen["folders"] if f != file.path]
        if file.path not in chosen["folders"]:
            folders.append(file.path)
        self._show_dialog("setup", {**self.status, "selection": {**chosen, "folders": folders}})

    def _show_dialog(self, screen, current=None):
        dialog = Adw.Dialog(content_width=480, content_height=600)

        def finished():
            dialog.close()
            self.reload_status()
        if screen == "renew":
            page = self._sign_in = SignIn(self.service, True, finished)
            dialog.connect("closed", lambda _: page.stop())
        else:
            page = Setup(self.service, finished, current or self.status)
        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=page, hscrollbar_policy=Gtk.PolicyType.NEVER))
        view.add_top_bar(Adw.HeaderBar(decoration_layout=":close", show_title=False))
        dialog.set_child(view)
        dialog.present(self)

    def show_screen(self, screen):
        if not self.status or self.status["state"] == "signed_out":
            return
        state = self.status["state"]
        decide = lambda choice: self.service.call("decide", choice, failed=self._warn)
        if screen in ("renew", "setup"):
            self._show_dialog(screen)
        elif screen == state == "mass_delete":
            self._ask("Delete these files everywhere?", "More than half of your synced files are gone from one side. "
                      "If you didn't delete them, bring them back.",
                      [("delete", "Delete them", True)] * self.status["can_delete"]
                      + [("restore", "Bring them back", False)], decide)
        elif screen == state == "needs_resync":
            self._ask("Compare both sides?", "Every file from both sides will be kept. Files you deleted recently "
                      "may come back.", [("restore", "Compare and combine", False)], decide)
        elif screen == "conflicts":
            self.go("conflicts", "")
        elif screen == "skipped":
            Skipped(self.service, self.toast).present(self)
        elif screen == "retry":
            self.sync_now()
        elif screen == "resume":
            self.pause()
