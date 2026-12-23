import sys, time
from pathlib import Path
import os
import gi
gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Graphene, Gtk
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
    b.selection.select_item(3000, True); chosen = b.selected(); adj = b.get_visible_child().get_vadjustment()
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
    service.push(state="syncing", progress=dict(p, files=0)); assert sync.get_visible() and sync.face.get_visible_child_name() == "checking" and not win.sync_bar.get_visible() and win.synced.get_label() == "Checking for changes" and sync.detail.get_label() == "9 items so far"
    # what it's copying right now, in the panel and at the bottom of the window
    service.push(progress=dict(p, current=["Photos/IMG_1.heic", "b.txt", "c.txt"])); assert sync.file.get_label() == "Copying IMG_1.heic and 2 more" and sync.file.get_visible() and win.synced.get_label() == "Copying IMG_1.heic and 2 more, 1 MB of 4 MB"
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
    # a long file name is shortened, never widening the window past a small screen
    from icloud_sync.ui.window import first_size
    service.push(state="syncing", progress=dict(p, current=["Photos/" + "a long name " * 15 + ".m4a", "b.txt"]))
    assert win.measure(Gtk.Orientation.HORIZONTAL, -1)[0] < 800, win.measure(Gtk.Orientation.HORIZONTAL, -1)
    assert win.synced.get_tooltip_text() == win.synced.get_label()       # all of it, on hover
    service.push(state="idle", progress=None)
    assert first_size([(1920, 1080)]) == first_size([]) == (1000, 640) and first_size([(1920, 1080), (960, 640)]) == (860, 520)
    # while a game runs: says so, with nothing to press, and the bar stays away
    service.push(state="gaming"); assert sync.get_visible() and sync.title.get_label() == "Paused while you play" and not sync.button.get_visible()
    assert sync.now.get_label() == "Carries on when the game closes" and win.synced.get_label() == "Paused while you play" and not win.sync_bar.get_visible()
    service.push(state="idle"); assert sync.button.get_visible()
    # Move to…: one level at a time, never into itself, and the top of iCloud Drive is a place too
    from icloud_sync.ui.filedialogs import MoveTo, Properties
    work = File(demo.FILES[""][2]); moved = []
    m = MoveTo(work, service, moved.append); m.present(win); until(lambda: m.list.get_row_at_index(0) is not None)
    names = lambda: [r.path for r in iter(lambda i=iter(range(99)): m.list.get_row_at_index(next(i)), None)]
    assert "Work" not in names() and "Family" in names() and not m.here.get_sensitive()      # it's already here
    m.go("Family"); assert m.here.get_sensitive(); m.chosen(); assert moved == ["Family"]
    m = MoveTo(File(demo.FILES["Work"][0]), service, moved.append); m.present(win); s = time.monotonic(); until(lambda: time.monotonic() - s > .2)
    assert not m.here.get_sensitive() and m.list.get_row_at_index(0) is None      # its only neighbour would be itself; m.go(""); assert m.here.get_sensitive(); m.close()
    calls = len(service.calls); win.move_into("Work/Clients", ""); assert service.calls[calls] == ("move", ("Work/Clients", "Clients"))
    # many at once: Ctrl/Shift+click, Copy/Cut/Paste, dragging a group, Move to… and Delete for all of them
    view_before = b.get_visible_child_name(); win.view_buttons["icons"].set_active(True); win.go("folder", "Work"); until(lambda: b.store.get_n_items() == len(demo.FILES["Work"]))
    acts = lambda *n: [win.lookup_action(x).get_enabled() for x in n]
    b.selection.select_item(1, True); b.selection.select_item(2, False)
    picked = [f.path for f in b.chosen()]; assert picked == [demo.FILES["Work"][1]["path"], demo.FILES["Work"][2]["path"]]
    assert acts("copy", "cut", "move-to", "trash") == [True] * 4 and acts("rename", "open", "properties") == [False] * 3
    assert [f.path for f in b.dragging(b.store.get_item(1))] == picked              # dragging one of them takes both
    assert [f.path for f in b.dragging(b.store.get_item(0))] == ["Work/Clients"]       # any other goes alone
    calls = len(service.calls); win.move_into(picked, "Work/Clients"); until(lambda: any(c[0] == "paste" for c in service.calls[calls:]))
    assert next(c for c in service.calls[calls:] if c[0] == "paste") == ("paste", (picked, "Work/Clients", True))
    calls = len(service.calls); win.move_into(["Work/Clients"], "Work/Clients/Sub"); win.move_into(picked, "Work")
    pause(.1); assert not [c for c in service.calls[calls:] if c[0] in ("move", "paste")]   # into itself, or already there
    assert not acts("paste")[0]; win.lookup_action("copy").activate(None); assert acts("paste")[0]
    win.go("folder", "Family"); until(lambda: b.store.get_n_items() == len(demo.FILES["Family"]))
    calls = len(service.calls); win.lookup_action("paste").activate(None); until(lambda: any(c[0] == "paste" for c in service.calls[calls:]))
    assert next(c for c in service.calls[calls:] if c[0] == "paste") == ("paste", (picked, "Family", False)) and acts("paste")[0]  # a copy can be pasted again
    win.go("folder", "Work"); until(lambda: b.store.get_n_items() == len(demo.FILES["Work"]))
    b.selection.select_item(1, True); b.selection.select_item(2, False); win.lookup_action("cut").activate(None)
    win.go("folder", ""); until(lambda: b.store.get_n_items() == len(demo.FILES[""]))
    calls = len(service.calls); win.lookup_action("paste").activate(None); until(lambda: any(c[0] == "paste" for c in service.calls[calls:]))
    assert next(c for c in service.calls[calls:] if c[0] == "paste") == ("paste", (picked, "", True)) and not acts("paste")[0]  # a cut goes once
    win.go("recent", ""); assert not acts("paste")[0]
    win.go("folder", "Work"); until(lambda: b.store.get_n_items() == len(demo.FILES["Work"]))
    grid = b._views["icons"]; b.selection.select_item(0, True); b.selection.select_item(1, False)
    until(lambda: any(w.get_css_name() == "child" and w.get_width() for w in walk(grid)))
    tile = next(w for w in walk(grid) if w.get_css_name() == "child" and w.get_width())
    icon = next(w for w in walk(tile) if w.has_css_class("picture"))
    ok, spot = icon.compute_point(grid, Graphene.Point().init(icon.get_width() / 2, icon.get_height() / 2))
    ok, gap = tile.compute_point(grid, Graphene.Point().init(3, 3))             # a cell's corner, around the icon
    assert b._on_item(grid, spot.x, spot.y) and not b._on_item(grid, gap.x, gap.y)
    bottom = (20, grid.get_height() - 10); C, S = Gdk.ModifierType.CONTROL_MASK, Gdk.ModifierType.SHIFT_MASK
    box = lambda a, z, state=0: (b._box_begin(grid, *a, state), b._box_update(grid, *z), b._box_end(grid))
    b._box_begin(grid, spot.x, spot.y); assert len(b.chosen()) == 2 and b._box is None        # on an icon: drags, no box
    box(bottom, bottom, S); assert len(b.chosen()) == 2                                       # Ctrl or Shift keeps them
    box(bottom, bottom, C); assert len(b.chosen()) == 2
    box(bottom, bottom); assert b.chosen() == [] and win.count.get_label().startswith(f"{len(demo.FILES['Work'])} items")
    # the box picks what its icons or names touch, not the cells around them
    tiles = sorted((w for w in walk(grid) if w.has_css_class("tile") and w.get_mapped() and w.cell.get_item()), key=lambda w: w.cell.get_position())
    icon1 = next(w for w in walk(tiles[1]) if w.has_css_class("picture")); ok, r1 = icon1.compute_bounds(grid)
    ok, cell1 = tiles[1].get_parent().compute_bounds(grid)
    assert cell1.get_x() < r1.get_x() - 4                                                     # there is a gap to start in
    box((cell1.get_x() + 2, r1.get_y() + 5), (r1.get_x() + 5, r1.get_y() + 10))
    assert [f.path for f in b.chosen()] == [tiles[1].cell.get_item().path]                   # only the icon it reaches
    box((cell1.get_x() + 2, r1.get_y() + 5), (cell1.get_x() + 3, r1.get_y() + 10)); assert b.chosen() == []  # just the gap
    b.selection.select_item(0, True); box((cell1.get_x() + 2, r1.get_y() + 5), (r1.get_x() + 5, r1.get_y() + 10), C)
    assert len(b.chosen()) == 2 and grid.box is None and b._box is None
    win.view_buttons["list"].set_active(True); table = b._views["list"]
    until(lambda: any(w.has_css_class("file-row") and w.get_width() for w in walk(table)))
    row = next(w for w in walk(table) if w.has_css_class("file-row") and w.get_width()); name = row.get_last_child()
    text = name.get_layout().get_pixel_extents()[1].width
    ok, on = name.compute_point(table, Graphene.Point().init(min(text, 10), name.get_height() / 2))
    ok, off = name.compute_point(table, Graphene.Point().init(text + 30, name.get_height() / 2))
    assert name.get_width() > text + 40 and b._on_item(table, on.x, on.y) and not b._on_item(table, off.x, off.y)
    win.view_buttons["icons"].set_active(True)
    b.select_all(); assert len(b.chosen()) == len(demo.FILES["Work"]) and win.count.get_label().startswith(f"{len(demo.FILES['Work'])} of ")
    b.selection.select_item(1, True); b.selection.select_item(2, False)
    m = MoveTo(b.chosen(), service, moved.append); assert m.get_title() == "Move 2 Items"
    win.lookup_action("trash").activate(None); until(lambda: win.get_visible_dialog() is not None)
    d = win.get_visible_dialog(); assert d.get_heading() == "Delete 2 items?"; calls = len(service.calls); d.emit("response", "delete")
    until(lambda: [c for c in service.calls[calls:] if c[0] == "trash"].__len__() == 2)
    assert [c[1][0] for c in service.calls[calls:] if c[0] == "trash"] == picked
    win.show_menu(b.get_visible_child(), 5, 5)
    win.view_buttons[view_before].set_active(True)
    # Properties
    p = Properties(File(demo.FILES[""][4]), None, service); p.present(win)
    facts = {t: r.get_subtitle() for t, r in p.rows.items()}
    assert facts["Name"] == "Budget 2027.xlsx" and facts["Size"] == "48.0\xa0kB (48,000 bytes)" and facts["Kind"] == "Office Open XML workbook" and facts["Where"] == "iCloud Drive" and facts["Status"] == "In iCloud" and facts["On this computer"] == "No, only in iCloud", facts
    p.close(); p = Properties(File(demo.FILES["Work"][0]), None, service); p.present(win)
    until(lambda: p.rows["Size"].get_subtitle() != "Counting…"); assert p.rows["Size"].get_subtitle() == "1 item (subfolders not counted)" and p.rows["Where"].get_subtitle() == "iCloud Drive/Work"; p.close()
    # Open With lists apps, and the file menu offers it with Move to… and Properties
    from icloud_sync.ui.openwith import OpenWith
    import tempfile; note = tempfile.NamedTemporaryFile(suffix=".txt", delete=False); note.write(b"hi"); note.close()
    o = OpenWith(note.name, "note.txt", print); o.present(win); assert o.list.get_row_at_index(0) is not None and o.always.get_title().startswith("Always use for"); o.close()
    for name in ("open-with", "move-to", "properties"): assert win.lookup_action(name) is not None
    # Choosing folders with checkboxes, like on a Mac
    from icloud_sync.ui.folderpicker import FolderPicker
    from icloud_sync.ui.setup import Setup
    pk = FolderPicker(service, None); until(lambda: "Work" in pk.nodes)
    pk.toggle("Work"); assert pk.selection() == {"folders": ["Work"], "files": False, "loose": []} and pk.state("Work") == "on" and pk.state("Family") == "off"
    pk._children(pk.nodes["Work"]); until(lambda: pk.nodes["Work"].names is not None)
    inside = pk.nodes["Work"].names; assert "Clients" in inside
    pk.toggle("Work/Clients"); assert pk.state("Work/Clients") == "off" and pk.state("Work") == "some" and pk.loose == {"Work"} and pk.chosen == {f"Work/{n}" for n in inside if n != "Clients"}
    pk.toggle("Work"); assert pk.chosen == {"Work"} and pk.loose == set(); pk.toggle(pk.top.get_item(0).path); assert pk.selection()["files"]
    # later: Change synced files starts from what's kept, offers to free space, and passes it all on
    done = []; s = Setup(service, lambda: done.append(1), {"selection": {"folders": ["Pages"], "files": True, "loose": []}, "sync_path": "", "local_path": "/home/you/iCloud Drive"})
    assert not s.everything and s.picker.selection() == {"folders": ["Pages"], "files": True, "loose": []} and s.go.get_sensitive()
    s.picker.toggle("Family"); s._preview(); until(lambda: any(isinstance(w, Gtk.Button) and w.get_label() == "Start syncing" for w in walk(s)))
    assert s.free is not None and s.free.get_active() and "310 files" in s.free.get_title()
    next(w for w in walk(s) if isinstance(w, Gtk.Button) and w.get_label() == "Start syncing").emit("clicked"); until(lambda: done)
    assert ("setup_sync", ("", "/home/you/iCloud Drive", {"folders": ["Family", "Pages"], "files": True, "loose": []}, True)) in service.calls
    # the folder menu offers keeping a folder here, or not, once only some are kept
    service.push(state="idle", sync_path="", selection={"folders": ["Family"], "files": False, "loose": []}, local_path="/home/you/iCloud Drive")
    assert win._keep_entry(File(demo.FILES[""][0])) == [("Stop Keeping on This Computer", "keep-here")]
    assert win._keep_entry(File(demo.FILES[""][1])) == [("Keep on This Computer", "keep-here")] and win._keep_entry(File(demo.FILES[""][3])) == []
    assert win.local_path(File(demo.FILES[""][1])) is None and win.local_path(File(demo.FILES[""][0])) == "/home/you/iCloud Drive/Family"
    service.push(sync_path="Work", selection=None, local_path="/home/you/Work")
    # files that can't sync: listed with why, and Try Again / Ignore / Sync Again
    from icloud_sync.ui.skipped import Skipped
    service.push(skipped=["Slides.key"], ignored=0); row = win.rows["Can't sync"]; assert row.get_visible() and row.badge.get_label() == "1"
    sk = Skipped(service, print); sk.present(win)
    labels = lambda: [w.get_label() for w in walk(sk.get_child()) if isinstance(w, Gtk.Button) and w.get_label()]
    titles = lambda: [w.get_title() for w in walk(sk.get_child()) if isinstance(w, Adw.ActionRow)]
    until(lambda: "Try Again" in labels()); assert "Slides.key" in titles() and "Ignore" in labels()
    next(w for w in walk(sk.get_child()) if isinstance(w, Gtk.Button) and w.get_label() == "Ignore").emit("clicked")
    until(lambda: "Sync Again" in labels()); assert ("ignore", (["Work/Slides.key"],)) in service.calls and "Try Again" not in labels()
    assert row.get_visible() and row.badge.get_label() == ""      # still there, so ignored files can be brought back
    next(w for w in walk(sk.get_child()) if isinstance(w, Gtk.Button) and w.get_label() == "Sync Again").emit("clicked")
    until(lambda: "No files are being left out." in titles()); assert not row.get_visible(); sk.close()
    service.push(skipped=["Slides.key"], ignored=1)
    # a change made in another app (the Files app, a terminal) shows up at once in the open folder
    import tempfile; disk = tempfile.mkdtemp()
    service.push(sync_path="", local_path=disk, selection=None); win.go("folder", ""); until(lambda: win._watched == disk)
    calls = len(service.calls); open(os.path.join(disk, "from Files.txt"), "w").close()
    until(lambda: ("list", ("",)) in service.calls[calls:]); pause(.6)
    assert [c for c in service.calls[calls:] if c[0] == "list"] == [("list", ("",))]   # once for a burst
    win.go("recent", ""); assert win._watched is None and win._watch is None
    service.push(sync_path="Work", local_path="/home/you/Work"); win.go("folder", "")
    # the path along the bottom: a click opens that folder; other places have none
    crumbs = lambda: [w for w in walk(win.crumbs) if isinstance(w, Gtk.Button)]
    names = lambda: [next(l.get_label() for l in walk(c) if isinstance(l, Gtk.Label)) for c in crumbs()]
    view_before = b.get_visible_child_name(); win.view_buttons["list"].set_active(True)
    win.go("folder", "Work/Big"); until(lambda: count() == 5000)
    assert names() == ["iCloud Drive", "Work", "Big"] and win.title.get_label() == "Big" and win.crumbs.get_visible()
    # every other row is shaded, also after scrolling has reused the rows
    def striped():
        rows = [w for w in walk(b.get_visible_child()) if w.has_css_class("file-row") and w.get_mapped() and w.cell.get_item()]
        up = lambda w: w if w.get_css_name() == "row" else up(w.get_parent())
        return len(rows) > 10 and all(up(w).has_css_class("striped") == bool(w.cell.get_position() % 2) for w in rows)
    until(striped); scroll = b.get_visible_child().get_vadjustment()
    for where in (1111, 40000, 40024, 7): scroll.set_value(where); pause(.1); until(striped, 3)
    crumbs()[1].emit("clicked"); assert win.path == "Work" and names() == ["iCloud Drive", "Work"]
    crumbs()[1].emit("clicked"); assert win.path == "Work" and win.behind[-1] == ("folder", "Work/Big")      # already there
    win.go("recent", ""); assert not win.crumbs.get_visible(); win.go("folder", ""); assert names() == ["iCloud Drive"]
    win.view_buttons[view_before].set_active(True)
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
