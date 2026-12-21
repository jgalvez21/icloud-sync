import sys, time
from pathlib import Path
import gi
gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk
from PIL import Image
from icloud_sync.ui import app as app_module, demo
from icloud_sync.ui.preview import Preview
from icloud_sync.ui.window import Window
from icloud_sync.ui.browser import texture

tmp = Path(sys.argv[1]); work = tmp / "Work"; (work / "Big").mkdir(parents=True); (work / "Photos").mkdir()
for i in range(24): Image.effect_noise((800, 600), 50).convert("RGB").resize((3000, 2250)).save(work / "Photos" / f"p{i:02}.jpg")
(work / "Lease.pdf").write_bytes(demo.sample_pdf(3)); (work / "big.txt").write_text("some words on a line\n" * 60000)
item = lambda p, s=1000: demo.item(p, s, "synced")
demo.FILES["Work/Photos"] = [item(f"Work/Photos/p{i:02}.jpg") for i in range(24)]
demo.FILES["Work/Big"] = [item(f"Work/Big/file {i:05}.txt", i) for i in range(5000)]
demo.FILES["Cloud"] = [demo.item(f"Cloud/c{i}.jpg", 900) for i in range(400)]

class Service(demo.DemoService):
    slow = 0; fetching = most = 0
    def do_peek(self, path): return {"items": demo.FILES["Family"] + [demo.item("Cloud/old.txt", 5)], "stale": False} if path == "Seen" else None
    def call(self, method, *args, **k):
        if (method, args) != ("list", ("Seen",)): super().call(method, *args, **k)     # iCloud never answers for this one
    def do_open(self, path):
        here = work / path.removeprefix("Work/")
        return {"path": str(here), "read_only": False} if here.exists() else super().do_open(path)

service = Service(local_path=str(work))
app = Adw.Application(application_id="io.github.icloudsync.UiTest", flags=Gio.ApplicationFlags.NON_UNIQUE)
failure, longest = [], [0]

def walk(w):
    yield w
    c = w.get_first_child()
    while c: yield from walk(c); c = c.get_next_sibling()

def until(ready, limit=12):
    """Run the main loop until ready(); returns seconds taken and notes the longest freeze."""
    start = time.monotonic(); longest[0] = 0
    while not ready():
        a = time.monotonic(); GLib.MainContext.default().iteration(False); longest[0] = max(longest[0], time.monotonic() - a)
        assert time.monotonic() - start < limit, "timed out"
        time.sleep(.0005)
    return time.monotonic() - start

def pictures(win, at_least):
    icon = texture("image")
    shown = [w for w in walk(win.browser.get_visible_child()) if isinstance(w, Gtk.Image) and w.get_paintable() and w.get_paintable() is not icon
             and max(w.get_paintable().get_intrinsic_width(), w.get_paintable().get_intrinsic_height()) == 256]
    return len(shown) >= at_least

def checks(win):
    b = win.browser
    count = b.store.get_n_items
    until(lambda: count() == len(demo.FILES[""]))
    win.go("folder", "Work/Big"); t = until(lambda: count() == 5000 and win.area.get_visible_child_name() == "files")
    print(f"open 5,000 files: {t*1000:.0f} ms, longest freeze {longest[0]*1000:.0f} ms")
    assert longest[0] < .6
    b.selection.set_selected(3000); chosen = b.selected(); adj = b.get_visible_child().get_vadjustment()
    pause = lambda t: (lambda s: until(lambda: time.monotonic() - s > t))(time.monotonic())
    pause(1.2)
    for _ in range(4):      # this display draws slowly, and GTK drops a scroll made before its first layout
        adj.set_value(900); pause(1.2); before = adj.get_value()
        if before: break
    print("scrolled to", before, "of", adj.get_upper())
    demo.FILES["Work/Big"] = [dict(i, status="waiting") for i in demo.FILES["Work/Big"]]; demo.FILES["Work/Big"].insert(10, item("Work/Big/file 00009b.txt")); del demo.FILES["Work/Big"][50]
    start = time.monotonic(); win.load(quiet=True); until(lambda: b.store.get_item(10).name == "file 00009b.txt")
    print(f"refresh 5,000 files: {(time.monotonic()-start)*1000:.0f} ms, longest freeze {longest[0]*1000:.0f} ms")
    pause(1.2); print("selected kept", b.selected() is chosen, chosen.data["status"], count(), "scroll", adj.get_value())
    assert b.selected() is chosen and chosen.data["status"] == "waiting" and count() == 5000 and before > 0 and abs(adj.get_value() - before) < 200
    for view in ("list", "icons"):
        win.view_buttons[view].set_active(True); until(lambda: not GLib.MainContext.default().pending())
    win.go("folder", "Work/Photos"); t = until(lambda: pictures(win, 8)); print(f"photo thumbnails first time: {t*1000:.0f} ms, longest freeze {longest[0]*1000:.0f} ms")
    assert longest[0] < .3
    win.go("folder", "Work"); until(lambda: b.place == ("folder", "Work")); win.back(); t = until(lambda: b.place == ("folder", "Work/Photos") and pictures(win, 8)); print(f"photo thumbnails again: {t*1000:.0f} ms")
    # iCloud-only photos are fetched, three at a time at most
    win.go("folder", "Cloud"); until(lambda: pictures(win, 8)); assert b.pictures._running <= 3
    pause(2.5); fetched = lambda: {a[0] for m, a in service.calls if m == "fetch"}; near = len(fetched()); print("photos fetched without scrolling:", near, "of 400"); assert near < 120
    assert len([1 for m, a in service.calls if m == "fetch"]) == near      # none twice
    adj = b.get_visible_child().get_vadjustment(); adj.set_value(adj.get_upper()); until(lambda: "Cloud/c399.jpg" in fetched())
    # a folder seen before shows straight away, and stays when iCloud can't answer
    win.go("folder", "Seen"); until(lambda: count() == 1); assert b.store.get_item(0).name == "old.txt"
    pause(.4); assert win.area.get_visible_child_name() == "files"
    # columns stay open across a refresh
    win.view_buttons["columns"].set_active(True); win.go("folder", ""); until(lambda: b.place == ("folder", ""))
    b.columns[0].selection.set_selected([i["name"] for i in demo.FILES[""]].index("Work")); until(lambda: len(b.columns) == 2)
    b.columns[1].selection.set_selected(0); until(lambda: len(b.columns) == 3)
    win.load(quiet=True); s = time.monotonic(); until(lambda: time.monotonic() - s > .3); assert len(b.columns) == 3
    # Quick Look
    from icloud_sync.ui.browser import File
    def look(name, seen):
        p = Preview(win, service, File(item("Work/" + name)), win.open); p.present(); t = until(lambda: any(seen(w) for w in walk(p.body))); print(f"Quick Look {name}: {t*1000:.0f} ms, longest freeze {longest[0]*1000:.0f} ms"); return p
    look("Photos/p00.jpg", lambda w: isinstance(w, Gtk.Picture) and w.get_paintable().get_intrinsic_width() == 2400).close()
    look("big.txt", lambda w: isinstance(w, Gtk.TextView)).close()
    p = look("Lease.pdf", lambda w: isinstance(w, Gtk.Picture)); until(lambda: sum(isinstance(w, Gtk.Picture) for w in walk(p.body)) == 3); p.close()
    # adding files goes one at a time, carrying on after a failure
    done = []; service.do_upload = lambda path, folder: done.append(path) if path != "/bad" else (_ for _ in ()).throw(ValueError("no"))
    win.upload(["/a", "/bad", "/c"], ""); until(lambda: done == ["/a", "/c"] and not win._uploads)
    # sync progress: spinner while checking, then a filling pie, then gone
    sync = win.rows["Synced files"].sync; p = dict(done=1, files=4, bytes_done=1e6, bytes=4e6, seconds_left=None, listed=9)
    service.push(state="syncing", progress=dict(p, files=0)); assert sync.get_visible() and sync.face.get_visible_child_name() == "checking" and not win.sync_bar.get_visible() and win.synced.get_label() == "Checking iCloud"
    service.push(progress=p); assert sync.face.get_visible_child_name() == "copying" and sync.pie.fraction == .25 == win.sync_bar.get_fraction() and win.sync_bar.get_visible() and win.synced.get_label() == "1 MB of 4 MB, Waiting for iCloud to respond"
    service.push(progress=dict(p, speed=2_500_000)); assert sync.now.get_label() == "2.5 MB/s" and sync.button.get_label() == "Pause"
    service.push(progress=dict(p, still=150)); assert sync.button.get_label() == "Restart" and sync.face.get_visible_child_name() == "waiting" and win.synced.get_label().startswith("Stuck")
    service.push(state="offline", progress=None, next_try=time.time() + 240); assert sync.now.get_label() == "Trying again in about 4 min" and sync.button.get_label() == "Try now"; sync.button.emit("clicked"); assert service.calls[-1][0] == "sync_now"
    service.push(state="paused"); assert sync.button.get_label() == "Resume"
    assert not win.rows["iCloud Drive"].sync.get_visible(); service.push(state="idle", progress=None, next_try=time.time() + 600)
    # all done: still there, so you can check it's up to date and sync on demand
    assert sync.get_visible() and not win.sync_bar.get_visible() and sync.title.get_label() == "Up to date" and sync.face.get_visible_child_name() == "waiting" and sync.sign.get_icon_name() == "ics-synced-symbolic"
    assert sync.detail.get_label().startswith(("Synced just now", "Last synced")) and sync.now.get_label() == "Next check in about 10 min" and sync.button.get_label() == "Sync now"
    sync.button.emit("clicked"); assert service.calls[-1][0] == "sync_now" and not win.rows["iCloud Drive"].sync.get_visible()
    # About: links only once the project has an address
    from icloud_sync.ui.about import About, links
    texts = lambda d: [w.get_label() for w in walk(d.get_child()) if isinstance(w, Gtk.Button) and w.get_label()]
    assert links("") == [] and texts(About("")) == [] and texts(About("someone")) == ["Sponsor", "View on GitHub"] and links("someone")[0][1] == "https://github.com/sponsors/someone"
    # the keyring screen, and leaving it
    service.push(state="keyring"); assert win._screen == "keyring"; service.push(state="idle"); assert win._screen is None
    # closing during a sign-in cancels it
    service.push(state="signed_out"); win._sign_in._begin("a", "b"); until(lambda: hasattr(win._sign_in, "code")); win.leave()
    assert service.calls[-1][0] == "cancel_sign_in"

def activate(_):
    app_module.load_style(); Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
    win = Window(app, service); win.present()
    def go():
        try: checks(win)
        except BaseException:
            import traceback; traceback.print_exc(); failure.append(1)
        app.quit(); return False
    GLib.timeout_add(300, go)
app.connect("activate", activate); app.run([]); sys.exit(bool(failure))
