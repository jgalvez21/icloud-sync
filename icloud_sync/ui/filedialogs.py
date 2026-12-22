"""Move to… and Properties, from a file's menu."""
from datetime import datetime
from pathlib import Path
from gi.repository import Adw, Gio, GLib, Gtk
from .browser import STATUS, kind, size
from . import opener


def _row(title, value):
    return Adw.ActionRow(title=title, subtitle=value, subtitle_selectable=True, css_classes=["property"])


class Properties(Adw.Dialog):
    """Name, kind, size, where it is, when it changed and whether it's on this computer."""

    def __init__(self, file, local, service):
        super().__init__(title=file.name, content_width=420)
        self.file, self.local, self.service = file, local, service
        group = Adw.PreferencesGroup()
        self.rows = {}
        where = "iCloud Drive" + ("/" + file.path.rpartition("/")[0] if "/" in file.path else "")
        changed = datetime.fromisoformat(file.data["modified"]).astimezone()
        on_disk = local and Path(local).exists()
        facts = [("Name", file.name),
                 ("Kind", "Folder" if file.is_dir else self._kind(local if on_disk else file.name)),
                 ("Size", "Counting…" if file.is_dir else f"{size(file)} ({file.data['size']:,} bytes)"),
                 ("Where", where),
                 ("Modified", f"{changed:%-d %B %Y, %H:%M}"),
                 ("Status", STATUS[file.data["status"]][1]),
                 ("On this computer", local if on_disk else "No, only in iCloud")]
        for title, value in facts:
            self.rows[title] = _row(title, value)
            group.add(self.rows[title])
        page = Adw.PreferencesPage()
        page.add(group)
        view = Adw.ToolbarView(content=page)
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        if file.is_dir:
            self._count()

    @staticmethod
    def _kind(path):
        text = Gio.content_type_get_description(opener.content_type(path) if Path(path).exists()
                                                else Gio.content_type_guess(path, None)[0])
        return text[:1].upper() + text[1:]

    def _count(self):
        """A folder's size and how many items are inside, counted on this computer or listed from iCloud."""
        if self.local and Path(self.local).is_dir():
            total = count = 0
            for entry in Path(self.local).rglob("*"):
                try:
                    if entry.is_file(follow_symlinks=False):
                        total += entry.stat().st_size
                    count += 1
                except OSError:
                    pass
            self._counted(total, count)
            return

        def listed(listing):
            items = listing["items"]
            self._counted(sum(i["size"] for i in items if not i["is_dir"]), len(items), shallow=True)
        self.service.call("list", self.file.path, done=listed, failed=lambda *_: self.rows["Size"].set_subtitle("—"))

    def _counted(self, total, count, shallow=False):
        items = f"{count:,} item{'' if count == 1 else 's'}"
        text = f"{GLib.format_size(total)}, {items}" if not shallow else f"{items} (subfolders not counted)"
        self.rows["Size"].set_subtitle(text)


class MoveTo(Adw.Dialog):
    """Pick a folder in iCloud Drive, one level at a time, and move the files or folders there."""

    def __init__(self, files, service, move):
        """move(folder) does the move; folder is "" for the top of iCloud Drive."""
        files = files if isinstance(files, list) else [files]
        title = f"Move “{files[0].name}”" if len(files) == 1 else f"Move {len(files)} Items"
        super().__init__(title=title, content_width=400, content_height=520)
        self.files, self.service, self.move, self.folder = files, service, move, ""
        self.list = Gtk.ListBox(css_classes=["navigation-sidebar"])
        self.list.connect("row-activated", lambda _l, row: self.go(row.path))
        self.where = Gtk.Label(xalign=0, css_classes=["dim", "small"], ellipsize=1, margin_start=12, margin_end=12, margin_top=6)
        self.up = Gtk.Button(icon_name="ics-up-symbolic", tooltip_text="Enclosing folder")
        self.up.connect("clicked", lambda _: self.go(self.folder.rpartition("/")[0]))
        self.here = Gtk.Button(label="Move Here", css_classes=["suggested-action"])
        self.here.connect("clicked", lambda _: self.chosen())
        cancel = Gtk.Button(label="Cancel")
        cancel.connect("clicked", lambda _: self.close())
        header = Adw.HeaderBar(show_end_title_buttons=False, show_start_title_buttons=False)
        header.pack_start(cancel)
        header.pack_start(self.up)
        header.pack_end(self.here)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(self.where)
        box.append(Gtk.ScrolledWindow(child=self.list, vexpand=True))
        view = Adw.ToolbarView(content=box)
        view.add_top_bar(header)
        self.set_child(view)
        self.go(files[0].path.rpartition("/")[0])

    def _moving(self, path):
        return any(f.is_dir and f.path == path for f in self.files)

    def _allowed(self, folder):
        """Not where they all are already, and a folder never into itself."""
        inside = any(f.is_dir and (folder == f.path or folder.startswith(f.path + "/")) for f in self.files)
        return not inside and any(f.path.rpartition("/")[0] != folder for f in self.files)

    def go(self, folder):
        self.folder = folder
        self.where.set_label("iCloud Drive" + (f" › {folder.replace('/', ' › ')}" if folder else ""))
        self.up.set_sensitive(bool(folder))
        self.here.set_sensitive(self._allowed(folder))
        while row := self.list.get_row_at_index(0):
            self.list.remove(row)

        def listed(listing):
            if folder != self.folder:
                return
            for item in listing["items"]:
                if item["is_dir"] and not self._moving(item["path"]):
                    row = Gtk.ListBoxRow()
                    line = Gtk.Box(spacing=10, margin_top=6, margin_bottom=6)
                    line.append(Gtk.Image(icon_name="ics-folder-symbolic"))
                    line.append(Gtk.Label(label=item["name"], xalign=0, hexpand=True, ellipsize=3))
                    line.append(Gtk.Image(icon_name="ics-forward-symbolic", css_classes=["dim"]))
                    row.set_child(line)
                    row.path = item["path"]
                    self.list.append(row)
        self.service.call("list", folder, done=listed, failed=lambda message, _k: self.where.set_label(message))

    def chosen(self):
        if self._allowed(self.folder):
            self.close()
            self.move(self.folder)
