"""Finder-style sync progress: a small pie that fills up, with the details one click away."""
import math
from gi.repository import Adw, Graphene, Gsk, Gtk
from ..reminders import activity, ago, copying, fraction, headline, next_check


class Pie(Gtk.Widget):
    def __init__(self, size=14):
        super().__init__(width_request=size, height_request=size, valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER,
                         accessible_role=Gtk.AccessibleRole.IMG)
        self.fraction = 0

    def set_fraction(self, value):
        self.fraction = max(0, min(1, value))
        self.queue_draw()

    def do_snapshot(self, snapshot):
        width, height = self.get_width(), self.get_height()
        x, y, radius, color = width / 2, height / 2, min(width, height) / 2 - .75, self.get_color()
        ring = Gsk.PathBuilder.new()
        ring.add_circle(Graphene.Point().init(x, y), radius)
        snapshot.append_stroke(ring.to_path(), Gsk.Stroke.new(1.5), color)
        if self.fraction <= 0:
            return
        inner, wedge = radius - 2, Gsk.PathBuilder.new()
        if self.fraction >= .999:
            wedge.add_circle(Graphene.Point().init(x, y), inner)
        else:
            angle = 2 * math.pi * self.fraction
            wedge.move_to(x, y)
            wedge.line_to(x, y - inner)
            wedge.svg_arc_to(inner, inner, 0, angle > math.pi, True, x + inner * math.sin(angle), y - inner * math.cos(angle))
            wedge.close()
        snapshot.append_fill(wedge.to_path(), Gsk.FillRule.WINDING, color)


class SyncButton(Gtk.MenuButton):
    """In the sidebar. Click it for speed, time left and what's going on, or to see it's all up to date."""

    def __init__(self, act):
        """act(name) calls the service."""
        super().__init__(css_classes=["flat", "sync-button"], valign=Gtk.Align.CENTER, visible=False,
                         tooltip_text="Show sync progress")
        self.pie, self.face, self.action = Pie(), Gtk.Stack(), None
        self.sign = Gtk.Image(pixel_size=14)
        for widget, name in ((Adw.Spinner(width_request=14, height_request=14), "checking"), (self.pie, "copying"),
                             (self.sign, "waiting")):
            self.face.add_named(widget, name)
        self.set_child(self.face)
        self.title = Gtk.Label(xalign=0, wrap=True, max_width_chars=30, css_classes=["heading"])
        self.bar = Gtk.ProgressBar(css_classes=["slim"])
        self.detail = Gtk.Label(xalign=0, wrap=True, max_width_chars=34, css_classes=["dim", "small", "numbers"])
        self.file = Gtk.Label(xalign=0, ellipsize=3, max_width_chars=34, css_classes=["small"])
        self.now = Gtk.Label(xalign=0, hexpand=True, wrap=True, max_width_chars=22, css_classes=["small", "numbers"])
        self.button = Gtk.Button(valign=Gtk.Align.CENTER, css_classes=["small-button"])
        self.button.connect("clicked", lambda _: act(self.action))
        foot = Gtk.Box(spacing=10)
        foot.append(self.now)
        foot.append(self.button)
        self.panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, width_request=270, css_classes=["sync-panel"])
        for widget in (self.title, self.bar, self.detail, self.file, foot):
            self.panel.append(widget)
        self.set_popover(Gtk.Popover(child=self.panel, position=Gtk.PositionType.RIGHT))

    def update(self, status):
        """status None hides it (another place in the sidebar shows the sync)."""
        now, button, self.action = activity(status) if status else ("", None, None)
        title, detail = headline(status) if button else ("", "")
        if status and not button and status["state"] in ("idle", "gaming"):
            title, detail, now = "Up to date", ago(status["last_sync"]), next_check(status)
            button, self.action = "Sync now", "sync_now"
            if status["state"] == "gaming":
                title, now = "Paused while you play", activity(status)[0]
                button, self.action = " ", None       # nothing to press: it carries on by itself
            if status.get("skipped"):
                n = len(status["skipped"])
                detail += f". {n} file{'' if n == 1 else 's'} can't sync"
        self.set_visible(bool(button))
        if not button:
            self.popdown()
            return
        done, stuck = fraction(status), self.action == "restart_sync"
        for label, text in ((self.title, title), (self.detail, detail), (self.now, now)):
            label.set_label(text)
        self.detail.set_visible(bool(detail))
        self.file.set_label(copying(status))
        self.file.set_visible(bool(self.file.get_label()))
        self.button.set_label(button)
        self.button.set_visible(self.action is not None)
        syncing = status["state"] == "syncing"
        self.bar.set_visible(syncing and done is not None)
        self.bar.set_fraction(done or 0)
        self.pie.set_fraction(done or 0)
        wrong = stuck or status["state"] == "error"
        self.sign.set_from_icon_name(f"ics-{'problem' if wrong else 'synced' if status['state'] == 'idle' else 'waiting'}-symbolic")
        self.now.set_css_classes(["small", "numbers", *(["status-problem"] if wrong else [])])
        self.face.set_visible_child_name("waiting" if stuck or not syncing else "checking" if done is None else "copying")
