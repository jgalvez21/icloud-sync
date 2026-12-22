"""A small second app, standing in for Ubuntu's desktop: fills the second screen and takes what's dropped on it into the folder given.
Like the desktop it moves the files, whatever the drag asks for, and writes text it gets into a .txt file."""
import shutil, sys
from pathlib import Path
import gi
gi.require_version("Gtk", "4.0"); gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk

FOLDER = Path(sys.argv[1])       # then, if given, the file that Ctrl+C copies
WANTED = ["text/uri-list", "text/plain", "text/plain;charset=utf-8"]

def dropped(_target, drop, _x, _y):
    def ready(drop, result):
        stream, kind = drop.read_finish(result)
        out = Gio.MemoryOutputStream.new_resizable()
        out.splice_async(stream, Gio.OutputStreamSpliceFlags.CLOSE_TARGET, GLib.PRIORITY_DEFAULT, None, lambda *_: took(drop, kind, out))

    def took(drop, kind, out):
        text = out.steal_as_bytes().get_data().decode()
        if kind == "text/uri-list":
            for uri in text.split():
                shutil.move(Gio.File.new_for_uri(uri).get_path(), FOLDER)
        else:
            (FOLDER / "Dragged Text.txt").write_text(text)
        drop.finish(Gdk.DragAction.COPY)
        print("took", kind, flush=True)
    drop.read_async(WANTED, GLib.PRIORITY_DEFAULT, None, ready)
    return True

def pressed(_keys, key, _code, state):
    if state & Gdk.ModifierType.CONTROL_MASK and key in (Gdk.KEY_c, Gdk.KEY_x):
        file = Gio.File.new_for_path(sys.argv[2])
        what = f"{'cut' if key == Gdk.KEY_x else 'copy'}\n{file.get_uri()}"
        CLIPBOARD().set_content(Gdk.ContentProvider.new_union([Gdk.ContentProvider.new_for_value(Gdk.FileList.new_from_list([file])),
                                                               Gdk.ContentProvider.new_for_bytes(CLIPPED, GLib.Bytes.new(what.encode()))]))
    elif state & Gdk.ModifierType.CONTROL_MASK and key == Gdk.KEY_v and CLIPBOARD().get_formats().contain_mime_type(CLIPPED):
        def opened(clipboard, result):
            clipboard.read_finish(result)[0].read_bytes_async(4096, GLib.PRIORITY_DEFAULT, None, moved, None)
        def moved(stream, result, _data):
            how, *uris = stream.read_bytes_finish(result).get_data().decode().split("\n")
            assert how == "cut"
            for uri in uris: shutil.move(Gio.File.new_for_uri(uri).get_path(), FOLDER)
        CLIPBOARD().read_async([CLIPPED], GLib.PRIORITY_DEFAULT, None, opened)
    elif state & Gdk.ModifierType.CONTROL_MASK and key == Gdk.KEY_v:
        def got(clipboard, result):
            for f in clipboard.read_value_finish(result).get_files():
                source = Path(f.get_path())
                shutil.copytree(source, FOLDER / source.name) if source.is_dir() else shutil.copy(source, FOLDER)
        CLIPBOARD().read_value_async(Gdk.FileList, GLib.PRIORITY_DEFAULT, None, got)
    return False

CLIPPED = "x-special/gnome-copied-files"
CLIPBOARD = lambda: Gdk.Display.get_default().get_clipboard()

def activate(app):
    win = Gtk.ApplicationWindow(application=app, decorated=False, default_width=160, default_height=160, title="Sink")
    area = Gtk.Box(hexpand=True, vexpand=True)
    target = Gtk.DropTargetAsync(actions=Gdk.DragAction.MOVE | Gdk.DragAction.COPY, formats=Gdk.ContentFormats.new(WANTED))
    target.connect("drag-enter", lambda *_: Gdk.DragAction.MOVE); target.connect("drag-motion", lambda *_: Gdk.DragAction.MOVE)
    target.connect("drop", dropped)
    area.add_controller(target); keys = Gtk.EventControllerKey(); keys.connect("key-pressed", pressed); win.add_controller(keys)
    win.set_child(area); win.fullscreen_on_monitor(Gdk.Display.get_default().get_monitors().get_item(1)); win.present(); print("ready", flush=True)

app = Gtk.Application(application_id="io.github.icloudsync.Sink", flags=Gio.ApplicationFlags.NON_UNIQUE)
app.connect("activate", activate); app.run([])
