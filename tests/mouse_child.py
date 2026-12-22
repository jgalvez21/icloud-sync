"""Drives the demo window with a simulated mouse on a headless GNOME screen (mutter's RemoteDesktop).
Run by test_mouse.py: mouse_child.py OUTDIR SCENARIO. Writes OUTDIR/SCENARIO.log and screenshots."""
import os, sys, threading, time
import gi
gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Graphene, Gtk
from icloud_sync.ui import app as app_module, demo
from icloud_sync.ui.window import Window

OUT, SCENARIO = sys.argv[1], sys.argv[2]
demo.FILES["Work"] = demo.FILES["Work"] + [demo.item(f"Work/Note {i}.txt", 900 + i) for i in range(14)]
service = demo.DemoService()
app = Adw.Application(application_id="io.github.icloudsync.Mouse", flags=Gio.ApplicationFlags.NON_UNIQUE)
log = open(os.path.join(OUT, f"{SCENARIO}.log"), "w")
say = lambda *a: print(*a, file=log, flush=True)

bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
def remote(path, method, args=None):
    iface = "org.gnome.Mutter.RemoteDesktop" + ("" if path.endswith("RemoteDesktop") else ".Session")
    return bus.call_sync("org.gnome.Mutter.RemoteDesktop", path, iface, method, args, None, 0, 5000, None)
session = remote("/org/gnome/Mutter/RemoteDesktop", "CreateSession").unpack()[0]
remote(session, "Start")
here = [0.0, 0.0]
def goto(x, y):
    remote(session, "NotifyPointerMotionRelative", GLib.Variant("(dd)", (x - here[0], y - here[1]))); here[:] = [x, y]
def button(down):
    remote(session, "NotifyPointerButton", GLib.Variant("(ib)", (272, down)))
remote(session, "NotifyPointerMotionRelative", GLib.Variant("(dd)", (-20000.0, -20000.0)))   # into the top-left corner

def walk(w):
    yield w
    c = w.get_first_child()
    while c:
        yield from walk(c); c = c.get_next_sibling()

win, changes = None, [0]
def shot(name):
    def do():
        w, h = win.get_width(), win.get_height(); snap = Gtk.Snapshot()
        Gtk.WidgetPaintable.new(win).snapshot(snap, w, h); node = snap.to_node()
        if node:
            win.get_native().get_renderer().render_texture(node, Graphene.Rect().init(0, 0, w, h)).save_to_png(os.path.join(OUT, name + ".png"))
        say("shot", name, len(win.browser.chosen()), win.browser._views["icons"].box is not None, changes[0])
        return False
    GLib.idle_add(do)

def drag(a, b):
    goto(*a); time.sleep(.3); button(True); time.sleep(.3)
    for i in range(1, 31):
        goto(a[0] + (b[0] - a[0]) * i / 30, a[1] + (b[1] - a[1]) * i / 30); time.sleep(.03)
        if i == 20:
            time.sleep(.3); shot("mid"); time.sleep(.3)
    time.sleep(.5); shot("over"); time.sleep(.4); button(False); time.sleep(1)
    shot("end"); time.sleep(.5)
    GLib.idle_add(lambda: (say("calls", [c for c in service.calls if c[0] in ("move", "paste")]),
                           say("picked", [f.path for f in win.browser.chosen()]), app.quit()))

def closeup(name):
    """The window buttons ten times as big, for looking at."""
    def do():
        ok, r = next(w for w in walk(win) if isinstance(w, Gtk.WindowControls) and w.get_mapped() and w.get_width() > 40).compute_bounds(win)
        snap = Gtk.Snapshot(); snap.scale(10, 10); Gtk.WidgetPaintable.new(win).snapshot(snap, win.get_width(), win.get_height()); node = snap.to_node()
        if node:
            area = Graphene.Rect().init(r.get_x() * 10, r.get_y() * 10, r.get_width() * 10, r.get_height() * 10)
            win.get_native().get_renderer().render_texture(node, area).save_to_png(os.path.join(OUT, name + ".png"))
        return False
    GLib.idle_add(do)

def press_buttons(spots):
    """Point at the window buttons, then press maximize: the window was maximized, so it shrinks."""
    goto(300, 400); time.sleep(.4); closeup("plain"); time.sleep(.4)
    goto(*spots["close"]); time.sleep(.6); shot("hover"); closeup("pointed"); time.sleep(.6)
    goto(*spots["maximize"]); time.sleep(.3); button(True); time.sleep(.1); button(False); time.sleep(1)
    xs = sorted(x for x, _ in spots.values())
    GLib.idle_add(lambda: (say("buttons", sorted(spots, key=lambda n: spots[n][0])),
                           say("apart", [round(b - a) for a, b in zip(xs, xs[1:])]), say("maximized", win.is_maximized()), app.quit()))

def activate(_app):
    global win
    if os.environ.get("MOUSE_DARK"):
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
    app_module.load_style()
    win = Window(app, service); win.set_default_size(1000, 700); win.present(); win.maximize()
    win.browser.selection.connect("selection-changed", lambda *a: changes.__setitem__(0, changes[0] + 1))

    def placed():
        grid = win.browser._views["icons"]
        tiles = sorted((w for w in walk(grid) if w.has_css_class("tile") and w.get_mapped() and w.cell.get_item()),
                       key=lambda w: w.cell.get_position())
        if len(tiles) < 8:
            return True
        sx, sy = win.get_native().get_surface_transform()
        def at(w, dx, dy):
            ok, p = w.compute_point(win, Graphene.Point().init(dx, dy)); return p.x + sx, p.y + sy
        if SCENARIO == "buttons":
            spots = {n: at(w, w.get_width() / 2, w.get_height() / 2) for w in walk(win) if isinstance(w, Gtk.Button) and w.get_mapped()
                     and w.get_ancestor(Gtk.WindowControls) for n in ("minimize", "maximize", "close") if w.has_css_class(n)}
            threading.Thread(target=press_buttons, args=(spots,), daemon=True).start()
            return False
        icon = lambda t: next(w for w in walk(t) if w.has_css_class("picture"))
        if SCENARIO == "box":       # from the gap at the corner of tile 1's cell to the middle of tile 3's icon
            a, b = at(tiles[1].get_parent(), 3, 3), at(icon(tiles[3]), 30, 30)
        else:                       # pick tiles 1 and 2, then drag 2 by its icon onto the folder (tile 0)
            win.browser.selection.select_item(1, True); win.browser.selection.select_item(2, False)
            a, b = at(icon(tiles[2]), 30, 30), at(icon(tiles[0]), 30, 30)
        threading.Thread(target=drag, args=(a, b), daemon=True).start()
        return False

    def ready():
        win.view_buttons["icons"].set_active(True); win.go("folder", "Work")
        GLib.timeout_add(500, placed)
        return False
    GLib.timeout_add(1500, ready)

app.connect("activate", activate)
GLib.timeout_add_seconds(30, lambda: (say("timeout"), app.quit()))
app.run([])
