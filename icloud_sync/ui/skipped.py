"""Files that can't sync: why, and what to do about them (Try Again, Ignore), plus the ones you left out."""
from datetime import datetime
from gi.repository import Adw, GLib, Gtk


def _when(stamp):
    if not stamp:
        return ""
    t = datetime.fromtimestamp(stamp).astimezone()
    return f"Last tried {t:%-d %b, %H:%M}"


class Skipped(Adw.Dialog):
    def __init__(self, service, failed):
        """failed(text) shows a problem in the window."""
        super().__init__(title="Files That Can't Sync", content_width=520, content_height=520)
        self.service, self.failed = service, failed
        self.page = Adw.PreferencesPage()
        view = Adw.ToolbarView(content=self.page)
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        self.groups = []
        self.load()

    def load(self):
        self.service.call("skipped_items", done=self._show, failed=lambda m, _k: self.failed(m))

    def _clear(self):
        for group in self.groups:
            self.page.remove(group)
        self.groups = []

    def _group(self, title, text=""):
        group = Adw.PreferencesGroup(title=title, description=text)
        self.page.add(group)
        self.groups.append(group)
        return group

    def _button(self, label, action, paths, style=None):
        button = Gtk.Button(label=label, valign=Gtk.Align.CENTER, css_classes=["small-button", *([style] if style else [])])
        button.connect("clicked", lambda b: self._do(b, action, paths))
        return button

    def _do(self, button, action, paths):
        button.set_sensitive(False)
        self.service.call(action, paths, done=lambda _: self.load(),
                          failed=lambda m, _k: (button.set_sensitive(True), self.failed(m)))

    def _show(self, found):
        self._clear()
        items, ignored = found["items"], found["ignored"]
        if not items and not ignored:
            empty = self._group("Everything syncs")
            empty.add(Adw.ActionRow(title="No files are being left out.", activatable=False))
            return
        if items:
            group = self._group("Can't sync", "These are left alone on both sides and tried again within about an "
                                "hour, or when they change. Ignore one to stop trying and stop hearing about it.")
            for item in items:
                where = item["folder"] or "iCloud Drive"
                when = "Trying again now" if item.get("now") else _when(item["at"])
                row = Adw.ActionRow(title=GLib.markup_escape_text(item["name"]), subtitle_lines=3,
                                    subtitle=GLib.markup_escape_text(f"{item['why']}\n{where} · {when}".rstrip(" ·")))
                row.add_prefix(Gtk.Image(icon_name="ics-problem-symbolic"))
                row.add_suffix(self._button("Try Again", "retry", [item["path"]]))
                row.add_suffix(self._button("Ignore", "ignore", [item["path"]], "flat"))
                group.add(row)
            if len(items) > 1:
                group.set_header_suffix(self._button("Ignore All", "ignore", [i["path"] for i in items], "flat"))
        if ignored:
            group = self._group("Ignored", "Left out of syncing. They stay where they are, in iCloud and here.")
            for item in ignored:
                row = Adw.ActionRow(title=GLib.markup_escape_text(item["name"]),
                                    subtitle=GLib.markup_escape_text(item["folder"] or "iCloud Drive"))
                row.add_suffix(self._button("Sync Again", "unignore", [item["path"]], "flat"))
                group.add(row)
