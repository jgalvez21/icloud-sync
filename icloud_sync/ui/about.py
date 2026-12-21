"""A small About box, as on a Mac."""
from gi.repository import Adw, Gtk
from .. import GITHUB_USER, REPOSITORY, __version__


def links(user=GITHUB_USER):
    """[(label, address)]. Empty until the project has a home."""
    if not user:
        return []
    return [("Sponsor", f"https://github.com/sponsors/{user}"), ("View on GitHub", f"https://github.com/{user}/{REPOSITORY}")]


class About(Adw.Dialog):
    def __init__(self, user=GITHUB_USER):
        super().__init__(content_width=320)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, css_classes=["about"])
        box.append(Gtk.Image(icon_name="io.github.icloudsync.App", pixel_size=96, margin_bottom=6))
        box.append(Gtk.Label(label="iCloud Sync", css_classes=["title-2"]))
        box.append(Gtk.Label(label=f"Version {__version__}", css_classes=["dim", "small"]))
        if user:
            box.append(Gtk.Label(label=f"Made by @{user}", margin_top=6))
        row = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER, margin_top=10, margin_bottom=10)
        for label, address in links(user):
            button = Gtk.Button(label=label, tooltip_text=address,
                                css_classes=["suggested-action"] if label == "Sponsor" else [])
            button.connect("clicked", lambda _b, address=address: Gtk.UriLauncher.new(address).launch(self.get_root(), None, None))
            row.append(button)
        if user:
            box.append(row)
        box.append(Gtk.Label(label="Free software under the MIT License. Syncing by rclone.\n"
                             "Not made by or connected with Apple. iCloud is a trademark of Apple Inc.",
                             wrap=True, justify=Gtk.Justification.CENTER, max_width_chars=40, css_classes=["dim", "small"]))
        view = Adw.ToolbarView(content=box)
        view.add_top_bar(Adw.HeaderBar(decoration_layout="close:", show_title=False))
        self.set_child(view)
