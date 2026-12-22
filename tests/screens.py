"""Draws screens off-screen to PNG files: python3 tests/screens.py OUTDIR [name...]"""
import os, subprocess, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
SCREENS = "icons list columns signin code phones renew setup preview_sync dark ended offline mass_delete empty many syncing stuck uptodate properties moveto openwith choose choose_preview skipped many box about finder finder_dark".split()

THEMED = ("dark", "finder_dark", "columns", "ended")
BUSY = dict(state="syncing", sync_path="", progress=dict(done=4240, files=10182, bytes_done=14.7e9, bytes=38.4e9, seconds_left=2300, listed=13735, speed=17_900_000, still=0))
STUCK = dict(BUSY, progress=dict(BUSY["progress"], speed=0, still=180))

def walk_all(w):
    yield w
    c = w.get_first_child()
    while c:
        yield from walk_all(c); c = c.get_next_sibling()
    if hasattr(w, "get_dialogs"):
        for d in w.get_dialogs() if callable(getattr(w, "get_dialogs", None)) else []:
            yield from walk_all(d)

def child(name, out):
    import gi
    gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")
    from gi.repository import Adw, Gio, GLib, Graphene, Gtk
    from icloud_sync.ui import app as app_module, demo
    from icloud_sync.ui.window import Window
    signed_out = dict(state="signed_out", sync_path=None)
    status = {"signin": signed_out, "code": signed_out, "phones": signed_out, "ended": dict(state="auth", days_left=0),
              "offline": dict(state="offline"), "mass_delete": dict(state="mass_delete"),
              "dark": dict(days_left=5, **BUSY), "syncing": BUSY, "stuck": STUCK,
              "uptodate": dict(state="idle", sync_path="", skipped=["Song.band"], next_try=time.time() + 600)}.get(name, {})
    if name == "many":
        demo.FILES[""] = [demo.item(f"A rather long file name number {i} é 🎉.txt", i * 999) for i in range(1000)]
    service = demo.DemoService(**status)
    service.stale = name == "offline"
    app = Adw.Application(application_id="io.github.icloudsync.Screens", flags=Gio.ApplicationFlags.NON_UNIQUE)

    def walk(widget):
        yield widget
        c = widget.get_first_child()
        while c:
            yield from walk(c)
            c = c.get_next_sibling()

    def click(win, text):
        next(w for w in walk(win) if isinstance(w, Gtk.Button) and w.get_label() == text).emit("clicked")

    def steps(win):
        if name in ("list", "columns"): win.view_buttons[name].set_active(True)
        if name.startswith("finder"):
            win.view_buttons["list"].set_active(True); win.go("folder", "Work")
            for _ in range(4): yield
            win.browser.selection.select_item(1, True)
        if name == "icons": win.browser.selection.select_item(1, True)
        if name == "columns": win.browser.columns[0].selection.select_item(2, True)
        if name in ("renew", "setup", "mass_delete"): win.show_screen(name)
        if name in ("properties", "moveto"):
            from icloud_sync.ui.browser import File
            from icloud_sync.ui.filedialogs import MoveTo, Properties
            yield
            (Properties(File(demo.FILES[""][3]), None, service) if name == "properties" else MoveTo(File(demo.FILES[""][3]), service, print)).present(win)
            yield
        if name in ("choose", "choose_preview"):
            win.show_screen("setup"); yield
            page = next(w for w in walk_all(win) if type(w).__name__ == "Setup")
            page.picker.toggle("Family"); page.picker.toggle(page.picker.top.get_item(0).path)
            work = next(i for i in range(page.picker.tree.get_n_items()) if page.picker.tree.get_item(i).get_item().path == "Work")
            page.picker.tree.get_item(work).set_expanded(True); yield
            page.picker.toggle("Work/Clients"); yield
            if name == "choose_preview":
                page._preview(); yield; yield
        if name == "many":
            win.go("folder", "Work"); yield; yield
            win.browser.selection.select_item(1, True); win.browser.selection.select_item(2, False)
            win.browser.selection.select_item(4, False); yield
            win.show_menu(win.browser.get_visible_child(), 330, 230); yield; yield
        if name == "box":
            win.go("folder", "Work")
            for _ in range(8): yield
            grid = win.browser._views["icons"]
            win.browser._box_begin(grid, 120, 20); win.browser._box_update(grid, 470, 120); yield; yield; yield; yield
        if name == "skipped":
            yield; win.show_screen("skipped"); yield; yield
        if name == "openwith":
            from icloud_sync.ui.openwith import OpenWith
            yield
            OpenWith("/usr/share/common-licenses/GPL-3", "Notes.txt", print).present(win)
            yield
        if name == "preview_sync":
            win.show_screen("setup"); yield; click(win, "Continue")
        if name in ("code", "phones"):
            page = win.start.get_content().get_child()
            page.apple_id.set_text("you@example.com"); page.password.set_text("x"); click(win, "Sign in"); yield
            if name == "phones": click(win, "Text me a code instead")
            else: page.code.set_text("000000")
        if name == "about":
            from icloud_sync.ui.about import About
            About("your-name").present(win)
        if name == "empty": win.go("folder", "Family")
        if name in ("syncing", "dark", "stuck", "uptodate"): win.rows["iCloud Drive"].sync.popup()
        yield

    def activate(_app):
        app_module.load_style()
        Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
        dark = name in ("dark", "columns", "finder_dark")
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK if dark else Adw.ColorScheme.FORCE_LIGHT)
        win = Window(app, service); win.present()
        todo = steps(win)

        def step():
            if next(todo, "end") != "end":
                return True
            GLib.timeout_add(2200, shoot)      # this display draws about once a second
            return False

        node = [None]

        def snap_node(snap):
            node[0] = snap.to_node()
            return node[0]

        def shoot():
            w, h = win.get_width(), win.get_height()
            snap = Gtk.Snapshot(); Gtk.WidgetPaintable.new(win).snapshot(snap, w, h)
            if not snap_node(snap):
                return True     # between frames; try again
            win.get_renderer().render_texture(node[0], Graphene.Rect().init(0, 0, w, h)).save_to_png(str(out / f"{name}.png"))
            if name in ("syncing", "dark", "stuck", "uptodate"):
                pop = win.rows["iCloud Drive"].sync.get_popover(); snap = Gtk.Snapshot(); w, h = pop.get_width(), pop.get_height()
                Gtk.WidgetPaintable.new(pop).snapshot(snap, w, h); node[0] = snap.to_node()
                if node[0]: pop.get_native().get_renderer().render_texture(node[0], Graphene.Rect().init(0, 0, w, h)).save_to_png(str(out / f"{name}-panel.png"))
            app.quit()
            return False
        GLib.timeout_add(500, step)
    app.connect("activate", activate)
    app.run([])

def draw(job):
    """Each screen gets its own off-screen display: windows sharing one can stall."""
    number, name, out = job
    display = f":{number}"
    server = subprocess.Popen(["gtk4-broadwayd", "--address", "127.0.0.1", "--port", str(8000 + number), display],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(0.5)
        env = {**os.environ, "GDK_BACKEND": "broadway", "BROADWAY_DISPLAY": display, "GSK_RENDERER": "cairo", "XDG_CACHE_HOME": str(out / "cache" / name)}
        Path(env["XDG_CACHE_HOME"]).mkdir(parents=True, exist_ok=True)
        if name not in THEMED:      # plain GNOME, as on a machine without a custom theme
            env["XDG_CONFIG_HOME"] = str(out / "no-theme")
        run = subprocess.run([sys.executable, __file__, "--child", name, str(out)], env=env, capture_output=True, text=True, timeout=12)
        err, ok = run.stderr, run.returncode == 0 and (out / f"{name}.png").exists()
    except subprocess.TimeoutExpired as e:
        err, ok = "timed out\n" + (e.stderr or b"").decode(), False
    finally:
        server.terminate(); server.wait()
    bad = [l[:250] for l in err.splitlines() if any(x in l for x in ("CRITICAL", "WARNING", "Error", "timed out", "  File")) and "frame_timings" not in l]
    print("\n     ".join(["ok   " + name if ok else "FAIL " + name, *dict.fromkeys(bad)]), flush=True)
    return ok and not bad

def main():
    from concurrent.futures import ThreadPoolExecutor
    out = Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)
    jobs = [(110 + n, name, out) for n, name in enumerate(sys.argv[2:] or SCREENS)]
    with ThreadPoolExecutor(6) as pool:
        return not all(list(pool.map(draw, jobs)))

if __name__ == "__main__":
    if sys.argv[1] == "--child":
        child(sys.argv[2], Path(sys.argv[3]))
    else:
        sys.exit(main())
