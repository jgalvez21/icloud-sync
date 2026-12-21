"""Open With: pick an app for one file, and optionally keep using it for that kind of file."""
from gi.repository import Adw, Gio, Gtk
from . import opener


class OpenWith(Adw.Dialog):
    def __init__(self, path, name, failed):
        """failed(text) when the app didn't start."""
        super().__init__(title=f"Open “{name}” With", content_width=400)
        self.path, self.failed = path, failed
        default, self.apps = opener.apps_for(path)
        self.list = Gtk.ListBox(css_classes=["boxed-list"], selection_mode=Gtk.SelectionMode.SINGLE)
        self.list.connect("row-activated", lambda *_: self.open.set_sensitive(True))
        self.list.connect("row-selected", lambda _l, row: self.open.set_sensitive(row is not None))
        for app in self.apps:
            row = Adw.ActionRow(title=app.get_display_name(), activatable=True,
                                subtitle="Default" if default and app.get_id() == default.get_id() else "")
            row.add_prefix(Gtk.Image(gicon=app.get_icon() or Gio.ThemedIcon.new("application-x-executable"), pixel_size=32))
            self.list.append(row)
        other = Adw.ActionRow(title="Other app…", activatable=True, subtitle="Find one with the system's app chooser")
        other.add_prefix(Gtk.Image(icon_name="system-search-symbolic", pixel_size=32))
        self.list.append(other)
        self.always = Adw.SwitchRow(title=f"Always use for {opener.describe(path)}",
                                    subtitle="Changes the default for every app on this computer")
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_top=12, margin_bottom=18,
                       margin_start=18, margin_end=18)
        page.append(self.list)
        options = Gtk.ListBox(css_classes=["boxed-list"], selection_mode=Gtk.SelectionMode.NONE)
        options.append(self.always)
        page.append(options)
        self.open = Gtk.Button(label="Open", css_classes=["suggested-action"], sensitive=False)
        self.open.connect("clicked", lambda _: self.choose())
        cancel = Gtk.Button(label="Cancel")
        cancel.connect("clicked", lambda _: self.close())
        header = Adw.HeaderBar(show_end_title_buttons=False, show_start_title_buttons=False)
        header.pack_start(cancel)
        header.pack_end(self.open)
        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=page, propagate_natural_height=True, max_content_height=520))
        view.add_top_bar(header)
        self.set_child(view)
        first = next((i for i, a in enumerate(self.apps) if default and a.get_id() == default.get_id()), 0)
        self.list.select_row(self.list.get_row_at_index(first))
        self.list.connect("row-activated", lambda _l, row: self.choose(row))

    def choose(self, row=None):
        row = row or self.list.get_selected_row()
        if row is None:
            return
        place, window = row.get_index(), self.get_root()
        self.close()
        if place >= len(self.apps):
            launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(self.path))
            launcher.set_always_ask(True)
            launcher.launch(window, None, None)
            return
        app = self.apps[place]
        if self.always.get_active() and not opener.remember(app, self.path):
            self.failed(f"Couldn't make {app.get_display_name()} the default.")
        if not opener.launch(window, app, self.path):
            self.failed(f"{app.get_display_name()} didn't open the file.")
