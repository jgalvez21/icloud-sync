"""A small second app, standing in for Ubuntu's Files: drag from its window to drop the files named on the command line.
Prints where the pointer is over it, so the test can find the window."""
import sys
import gi
gi.require_version("Gtk", "4.0"); gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, Gtk

def activate(app):
    win = Gtk.ApplicationWindow(application=app, decorated=False, default_width=160, default_height=160, title="Source")
    area = Gtk.Box(hexpand=True, vexpand=True)
    drag = Gtk.DragSource(actions=Gdk.DragAction.COPY | Gdk.DragAction.MOVE | Gdk.DragAction.LINK)     # what Files offers
    drag.connect("prepare", lambda *_: Gdk.ContentProvider.new_for_value(Gdk.FileList.new_from_list([Gio.File.new_for_path(p) for p in sys.argv[1:]])))
    drag.connect("drag-begin", lambda *_: print("began", flush=True))
    drag.connect("drag-end", lambda _s, d, delete: print("ended", int(d.get_selected_action()), delete, flush=True))
    drag.connect("drag-cancel", lambda _s, _d, why: print("cancelled", why.value_nick, flush=True))
    area.add_controller(drag)
    move = Gtk.EventControllerMotion()
    move.connect("motion", lambda _c, x, y: print("at", x, y, flush=True)); move.connect("enter", lambda _c, x, y: print("at", x, y, flush=True))
    area.add_controller(move)
    win.set_child(area); win.present()

app = Gtk.Application(application_id="io.github.icloudsync.Source", flags=Gio.ApplicationFlags.NON_UNIQUE)
app.connect("activate", activate); app.run([])
