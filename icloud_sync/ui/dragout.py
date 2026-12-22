"""Dragging or copying items out to other apps: Ubuntu's Files, the desktop, a browser.

They get copies, never the synced files themselves. Ubuntu's desktop moves whatever is dropped on it from the
same disk, whatever the drag asks for, and moving a synced file away would delete it from iCloud on every device."""
import shutil, threading, time, uuid
from pathlib import Path
from gi.repository import Gdk, Gio, GLib, GObject

COPIES = Path(GLib.get_user_cache_dir()) / "icloud-sync" / "dragged"
KEEP = 24 * 3600        # an app may still be reading its copy, so they go a day later
FILES = "text/uri-list"
CLIPPED = "x-special/gnome-copied-files"       # "cut" or "copy", then the files, one a line: how file managers tell which
SANDBOXED = "application/vnd.portal.filetransfer"      # how Flatpak and Snap apps get files
_offered = set()


class Items(GObject.Object):
    """What's dragged, for places inside this app. Other apps aren't offered it (they used to get the paths as text)."""
    def __init__(self, paths):
        super().__init__()
        self.paths = paths


class Copies(GObject.Object):
    """The files for other apps. Nothing is copied until one of them asks for them."""
    def __init__(self, sources, failed):
        super().__init__()
        self.sources, self.failed = sources, failed
        self.place, self.files, self.waiting, self.dropped = COPIES / uuid.uuid4().hex, None, [], False

    def get(self, ready):
        """ready(files) once they're copied; None if they couldn't be."""
        if self.files is not None and all(f.exists() for f in self.files):      # else they were moved away: copy again
            return ready(self.files)
        self.waiting.append(ready)
        if len(self.waiting) == 1:
            threading.Thread(target=self._copy, daemon=True).start()

    def _copy(self):
        made, error = [], None
        try:
            shutil.rmtree(self.place, ignore_errors=True)
            self.place.mkdir(parents=True)
            for source in self.sources:
                target = self.place / source.name
                shutil.copytree(source, target, symlinks=True) if source.is_dir() else shutil.copy2(source, target)
                made.append(target)
        except OSError as e:          # shutil.Error is one too
            made, error = None, e
        GLib.idle_add(self._copied, made, error)

    def _copied(self, made, error):
        self.files, waiting, self.waiting = made, self.waiting, []
        if made is None or self.dropped:
            self._remove()
        if error and not self.dropped:
            self.failed(error)
        for ready in waiting:
            ready(made)
        return False

    def drop(self):
        """The drag was called off, so nobody needs the copies."""
        self.dropped = True
        if not self.waiting:
            self._remove()

    def _remove(self):
        threading.Thread(target=shutil.rmtree, args=(self.place, True), daemon=True).start()


def _serialize(serializer, *_):
    def ready(files):
        if files is None:
            return serializer.return_error(GLib.Error("Couldn't copy the files"))
        value = GObject.Value(Gdk.FileList, Gdk.FileList.new_from_list([Gio.File.new_for_path(str(f)) for f in files]))
        Gdk.content_serialize_async(serializer.get_output_stream(), serializer.get_mime_type(), value,
                                    serializer.get_priority(), serializer.get_cancellable(), written)

    def written(_source, result):
        try:
            Gdk.content_serialize_finish(result)
            serializer.return_success()
        except GLib.Error as e:
            serializer.return_error(e)
    serializer.get_value().get(ready)


def _offer():
    """Tell GTK which ways the copies can be handed over: the same as for any file, but never as text."""
    known = Gdk.ContentFormats.new_for_gtype(Gdk.FileList).union_serialize_mime_types()
    for kind in (SANDBOXED, FILES):
        if kind not in _offered and known.contain_mime_type(kind):
            _offered.add(kind)
            Gdk.content_register_serializer(Copies, kind, _serialize)


def provider(files, local_path, failed):
    """For a drag or copy of files: (what to hand over, the copies for other apps). No copies if none are on this computer."""
    here = [Path(p) for p in map(local_path, files) if p and Path(p).exists()]
    inside = Gdk.ContentProvider.new_for_value(Items([f.path for f in files]))
    if not here:
        return inside, None
    _offer()
    copies = Copies(here, failed)
    return Gdk.ContentProvider.new_union([inside, Gdk.ContentProvider.new_for_value(copies)]), copies


def movable(files, local_path):
    """For files that were cut: where they really are, so the file manager they're pasted in moves them itself.
    Nothing leaves iCloud unless that paste happens."""
    here = [Path(p) for p in map(local_path, files) if p and Path(p).exists()]
    text = "\n".join(["cut", *(p.as_uri() for p in here)])
    return Gdk.ContentProvider.new_for_bytes(CLIPPED, GLib.Bytes.new(text.encode())) if here else None


def was_cut(text):
    return text.split("\n")[0].strip() == "cut"


def tidy():
    """Remove the copies made more than a day ago."""
    for place in COPIES.glob("*"):
        if time.time() - place.stat().st_mtime > KEEP:
            shutil.rmtree(place, ignore_errors=True)
