"""Choosing what to keep on this computer."""
from pathlib import Path
from gi.repository import Adw, Gio, GLib, Gtk
from .signin import button, label

def plural(n, word):
    return f"{n:,} {word}{'' if n == 1 else 's'}"

class Setup(Gtk.Box):
    def __init__(self, service, finished):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=14, valign=Gtk.Align.CENTER, hexpand=True)
        self.add_css_class("sheet")
        self.service, self.finished = service, finished
        self.everything, self.folders, self.folder, self.place = True, [], 0, None
        self.show_choice()
        service.call("list", "", done=self._got_folders, failed=lambda m, _: self._show_problem(m))

    def _clear(self, title, text):
        while child := self.get_first_child():
            self.remove(child)
        self.append(label(title, "title-2"))
        self.append(label(text, max_width_chars=50))
        self.problem = label("", "error", visible=False, max_width_chars=50)

    def _show_problem(self, message):
        self.problem.set_label(message)
        self.problem.set_visible(bool(message))

    def _got_folders(self, listing):
        self.folders = [i["name"] for i in listing["items"] if i["is_dir"]]
        self.folder_row.set_model(Gtk.StringList.new(self.folders))

    def _default_place(self):
        home = Path.home()
        return home / "iCloud Drive" if self.everything or not self.folders else home / "iCloud Drive" / self.folders[self.folder]

    def show_choice(self, problem=""):
        self._clear("Choose what to keep on this computer", "These files work offline and sync both ways. You can still browse the rest of iCloud Drive.")
        group = Adw.PreferencesGroup()
        every, one = Gtk.CheckButton(active=self.everything), Gtk.CheckButton(active=not self.everything)
        one.set_group(every)
        row = Adw.ActionRow(title="Everything in iCloud Drive", subtitle="All your files, always on this computer", activatable_widget=every)
        row.add_prefix(every); group.add(row)
        row = Adw.ActionRow(title="One folder", subtitle="Uses less space. The rest downloads when you open it", activatable_widget=one)
        row.add_prefix(one); group.add(row)
        self.folder_row = Adw.ComboRow(title="Folder", model=Gtk.StringList.new(self.folders), sensitive=not self.everything, selected=self.folder)
        group.add(self.folder_row)
        self.append(group)
        where = Adw.PreferencesGroup()
        self.place_row = Adw.ActionRow(title="Keep them in", activatable=True, subtitle_selectable=False)
        self.place_row.add_suffix(Gtk.Label(label="Change", css_classes=["accent"]))
        self.place_row.connect("activated", self._choose_place)
        where.add(self.place_row); self.append(where)
        self.append(self.problem); self._show_problem(problem)
        self.append(button("Continue", self._preview, "suggested-action", "pill"))
        every.connect("toggled", self._toggled)
        self.folder_row.connect("notify::selected", self._picked)
        self._refresh()

    def _toggled(self, check):
        self.everything = check.get_active()
        self.folder_row.set_sensitive(not self.everything)
        self._refresh()

    def _picked(self, row, _):
        self.folder = max(0, min(row.get_selected(), len(self.folders) - 1))
        self._refresh()

    def _refresh(self):
        place = str(self.place or self._default_place()).replace(str(Path.home()), "~", 1)
        self.place_row.set_subtitle(GLib.markup_escape_text(place))

    def _choose_place(self, _row):
        def chosen(dialog, result):
            try:
                self.place = Path(dialog.select_folder_finish(result).get_path())
                self._refresh()
            except GLib.Error:
                pass
        Gtk.FileDialog(title="Choose a folder on this computer").select_folder(self.get_root(), None, chosen)

    def _preview(self):
        if not self.everything and not self.folders:
            return self._show_problem("There are no folders in iCloud Drive yet.")
        path, place = "" if self.everything else self.folders[self.folder], str(self.place or self._default_place())
        self._clear("Comparing files", "Nothing is copied yet. This folder already has files, so each one is checked against iCloud. "
                    "A large iCloud Drive can take a minute or two.")
        self.append(Adw.Spinner(width_request=32, height_request=32, halign=Gtk.Align.CENTER))
        self.service.call("preview_sync", path, place, done=lambda p: self._show_preview(p, path, place),
                          failed=lambda m, _: self.show_choice(m))

    def _show_preview(self, p, path, place):
        self._clear("Ready to sync", "The first sync only combines files. Nothing is deleted on either side.")
        group = Adw.PreferencesGroup()
        size = GLib.format_size
        if p["empty"]:
            group.add(Adw.ActionRow(title="Download from iCloud", subtitle="Everything" if path == "" else f"All of {GLib.markup_escape_text(path)}"))
        else:
            group.add(Adw.ActionRow(title="Download from iCloud", subtitle=f"{plural(len(p['download']), 'file')}, {size(p['download_bytes'])}"))
            group.add(Adw.ActionRow(title="Upload to iCloud", subtitle=plural(len(p["upload"]), "file")))
        if not p["empty"] and p["differ"]:
            group.add(Adw.ActionRow(title="Different on each side", subtitle=f"{plural(len(p['differ']), 'file')}. Both versions will be kept"))
        group.add(Adw.ActionRow(title="Free space on this computer", subtitle=f"{size(p['free_bytes'])}. Syncing stops by itself before the disk is full"))
        self.append(group); self.append(self.problem)
        if p["fits"]:
            def start():
                go.set_sensitive(False)
                self.service.call("setup_sync", path, place, done=lambda _: self.finished(), failed=failed)
            def failed(message, _kind):
                go.set_sensitive(True)
                self._show_problem(message)
            go = button("Start syncing", start, "suggested-action", "pill")
            self.append(go)
        else:
            self._show_problem("There isn't enough free space on this computer. Choose one folder, or another disk.")
        self.append(button("Back", self.show_choice, "flat"))
