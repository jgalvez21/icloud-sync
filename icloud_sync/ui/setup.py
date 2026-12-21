"""Choosing what to keep on this computer."""
from pathlib import Path
from gi.repository import Adw, Gio, GLib, Gtk
from ..selection import describe
from .folderpicker import FolderPicker
from .signin import button, label

def plural(n, word):
    return f"{n:,} {word}{'' if n == 1 else 's'}"

class Setup(Gtk.Box):
    def __init__(self, service, finished, current=None):
        """current: the status, so changing what's synced starts from what's chosen now."""
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=14, valign=Gtk.Align.CENTER, hexpand=True)
        self.add_css_class("sheet")
        self.service, self.finished, self.place = service, finished, None
        chosen = current and current.get("selection")
        old = current and current.get("sync_path")
        if old:     # the earlier 'one folder' way: start from that folder ticked
            chosen = {"folders": [old], "files": False}
        self.everything = not chosen
        self.picker = FolderPicker(service, chosen, self._refresh)
        if current and current.get("local_path") and not old:
            self.place = Path(current["local_path"])
        self.show_choice()

    def _clear(self, title, text):
        while child := self.get_first_child():
            self.remove(child)
        self.append(label(title, "title-2"))
        self.append(label(text, max_width_chars=50))
        self.problem = label("", "error", visible=False, max_width_chars=50)

    def _show_problem(self, message):
        self.problem.set_label(message)
        self.problem.set_visible(bool(message))

    def show_choice(self, problem=""):
        self._clear("Choose what to keep on this computer", "These files work offline and sync both ways. You can still browse the rest of iCloud Drive.")
        group = Adw.PreferencesGroup()
        every, some = Gtk.CheckButton(active=self.everything), Gtk.CheckButton(active=not self.everything)
        some.set_group(every)
        row = Adw.ActionRow(title="Everything in iCloud Drive", subtitle="All your files, always on this computer", activatable_widget=every)
        row.add_prefix(every); group.add(row)
        row = Adw.ActionRow(title="Only the folders you choose", subtitle="Uses less space. The rest downloads when you open it", activatable_widget=some)
        row.add_prefix(some); group.add(row)
        self.append(group)
        if self.picker.get_parent():
            self.picker.get_parent().remove(self.picker)
        self.picker.set_visible(not self.everything)
        self.append(self.picker)
        where = Adw.PreferencesGroup()
        self.place_row = Adw.ActionRow(title="Keep them in", activatable=True, subtitle_selectable=False)
        self.place_row.add_suffix(Gtk.Label(label="Change", css_classes=["accent"]))
        self.place_row.connect("activated", self._choose_place)
        where.add(self.place_row); self.append(where)
        self.append(self.problem); self._show_problem(problem)
        self.go = button("Continue", self._preview, "suggested-action", "pill")
        self.append(self.go)
        every.connect("toggled", self._toggled)
        self._refresh()

    def _toggled(self, check):
        self.everything = check.get_active()
        self.picker.set_visible(not self.everything)
        self._refresh()

    def _refresh(self):
        place = str(self.place or Path.home() / "iCloud Drive").replace(str(Path.home()), "~", 1)
        self.place_row.set_subtitle(GLib.markup_escape_text(place))
        chosen = self.picker.selection()
        self.go.set_sensitive(self.everything or bool(chosen["folders"] or chosen["files"] or chosen["loose"]))

    def _choose_place(self, _row):
        def chosen(dialog, result):
            try:
                self.place = Path(dialog.select_folder_finish(result).get_path())
                self._refresh()
            except GLib.Error:
                pass
        Gtk.FileDialog(title="Choose a folder on this computer").select_folder(self.get_root(), None, chosen)

    def _preview(self):
        chosen = None if self.everything else self.picker.selection()
        place = str(self.place or Path.home() / "iCloud Drive")
        self._clear("Comparing files", "Nothing is copied yet. This folder already has files, so each one is checked against iCloud. "
                    "A large iCloud Drive can take a minute or two.")
        self.append(Adw.Spinner(width_request=32, height_request=32, halign=Gtk.Align.CENTER))
        self.service.call("preview_sync", "", place, chosen, done=lambda p: self._show_preview(p, chosen, place),
                          failed=lambda m, _: self.show_choice(m))

    def _show_preview(self, p, chosen, place):
        self._clear("Ready to sync", "The first sync only combines files. Nothing is deleted in iCloud.")
        group = Adw.PreferencesGroup()
        size = GLib.format_size
        if p["empty"]:
            group.add(Adw.ActionRow(title="Download from iCloud", subtitle=GLib.markup_escape_text(describe(chosen))))
        else:
            group.add(Adw.ActionRow(title="Download from iCloud", subtitle=f"{plural(len(p['download']), 'file')}, {size(p['download_bytes'])}"))
            group.add(Adw.ActionRow(title="Upload to iCloud", subtitle=plural(len(p["upload"]), "file")))
        if not p["empty"] and p["differ"]:
            group.add(Adw.ActionRow(title="Different on each side", subtitle=f"{plural(len(p['differ']), 'file')}. Both versions will be kept"))
        group.add(Adw.ActionRow(title="Free space on this computer", subtitle=f"{size(p['free_bytes'])}. Syncing stops by itself before the disk is full"))
        self.append(group)
        free = p.get("free") or {}
        self.free = None
        if free.get("files"):
            others = Adw.PreferencesGroup(title="Folders you no longer keep here")
            kept = free.get("kept", 0)
            self.free = Adw.SwitchRow(title=f"Remove them from this computer: {plural(free['files'], 'file')}, {size(free['bytes'])}",
                                      subtitle="They stay in iCloud and download again when you open them."
                                      + (f" {plural(kept, 'file')} not yet in iCloud {'stays' if kept == 1 else 'stay'} here." if kept else ""),
                                      active=True)
            others.add(self.free)
            self.append(others)
        self.append(self.problem)
        if p["fits"]:
            def start():
                go.set_sensitive(False)
                free = bool(self.free and self.free.get_active())
                self.service.call("setup_sync", "", place, chosen, free, done=lambda _: self.finished(), failed=failed)
            def failed(message, _kind):
                go.set_sensitive(True)
                self._show_problem(message)
            go = button("Start syncing", start, "suggested-action", "pill")
            self.append(go)
        else:
            self._show_problem("There isn't enough free space on this computer. Choose fewer folders, or another disk.")
        self.append(button("Back", self.show_choice, "flat"))
