"""Small pictures of photos and PDFs, made off the main thread and saved for next time."""
import hashlib, os, subprocess, threading, time
from collections import OrderedDict
from pathlib import Path
import gi
gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk

SIZE = 256
CACHE_LIMIT = 300 * 1024 ** 2
RETRY_FAILED = 24 * 3600
FETCH_LIMIT = 10 * 1024 ** 2    # don't download anything larger from iCloud just for a picture of it


def load_picture(path, limit):
    """The photo the right way up, and no larger than limit on either side."""
    info, width, height = GdkPixbuf.Pixbuf.get_file_info(path)
    if info and max(width, height) <= limit:
        picture = GdkPixbuf.Pixbuf.new_from_file(path)
    else:
        picture = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, limit, limit, True)
    return picture.apply_embedded_orientation()


def pdf_page(path, number, *scale):
    """One page as PNG data, or None. A separate program draws it, so a bad PDF can't take the app down."""
    try:
        run = subprocess.run(["pdftoppm", "-png", "-f", str(number), "-l", str(number), *map(str, scale), path],
                             capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return run.stdout if run.returncode == 0 and run.stdout else None


def _edged(page):
    """A grey edge, so a white page shows up on a white window."""
    width, height = page.get_width(), page.get_height()
    framed = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, width + 4, height + 4)
    framed.fill(0xb8b8bcff)
    page.copy_area(0, 0, width, height, framed, 2, 2)
    return framed


def make(path, out):
    """Write a thumbnail of path to out. False if that isn't possible."""
    try:
        if path.lower().endswith(".pdf"):
            data = pdf_page(path, 1, "-scale-to", SIZE - 4)
            if not data:
                return False
            loader = GdkPixbuf.PixbufLoader()
            loader.write(data)
            loader.close()
            picture = _edged(loader.get_pixbuf())
        else:
            picture = load_picture(path, SIZE)
        picture.savev(str(out), "png", ["compression"], ["1"])
        return True
    except (GLib.Error, OSError, TypeError, AttributeError):    # it just keeps its ordinary icon
        return False


class Thumbnailer:
    """Newest requests go first, so what's on screen beats what was scrolled past."""

    def __init__(self, folder, workers=None, later=GLib.idle_add, maker=make, load=str):
        self.folder, self.later, self.maker, self.load = Path(folder), later, maker, load
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._waiting, self._ready, self._stopped = [], threading.Condition(), False
        for _ in range(workers or max(2, min(4, (os.cpu_count() or 2) // 2))):
            threading.Thread(target=self._work, daemon=True).start()
        threading.Thread(target=self._trim, daemon=True).start()

    def saved(self, name, version):
        """(where its thumbnail goes, whether it's there). An empty file means making it failed."""
        key = hashlib.sha256(f"{name}\0{version}".encode("utf-8", "surrogateescape")).hexdigest()[:32]
        out = self.folder / f"{key}.png"
        try:
            info = out.stat()
        except OSError:
            return out, False
        return out, bool(info.st_size) or time.time() - info.st_mtime < RETRY_FAILED

    def request(self, path, version, done, name=None):
        """done(thumbnail or None) runs later. Returns a ticket for cancel(). name is what it's saved under."""
        ticket = [path, version, done, name or path]
        return self.enqueue(ticket)

    def enqueue(self, ticket):
        with self._ready:
            self._waiting.append(ticket)
            self._ready.notify()
        return ticket

    def cancel(self, ticket):
        with self._ready:
            if any(t is ticket for t in self._waiting):
                self._waiting = [t for t in self._waiting if t is not ticket]
        ticket[2] = None

    def stop(self):
        with self._ready:
            self._stopped = True
            self._ready.notify_all()

    def _work(self):
        while True:
            with self._ready:
                while not self._waiting and not self._stopped:
                    self._ready.wait()
                if self._stopped:
                    return
                ticket = self._waiting.pop()
            try:
                result = self._picture(*ticket[:2], ticket[3])
            except (OSError, GLib.Error):
                result = None
            self.later(self._finish, ticket, result)

    def _picture(self, path, version, name):
        out, there = self.saved(name, version)
        if not there:
            if not os.path.exists(path):
                return None     # not here right now, which says nothing about the file itself
            part = out.with_suffix(f".{threading.get_ident()}")
            if not self.maker(path, part):
                part.write_bytes(b"")
            part.replace(out)
        return self.load(str(out)) if out.stat().st_size else None

    def _finish(self, ticket, result):
        if ticket[2]:
            ticket[2](result)
        return False

    def _trim(self):
        files = sorted(((f.stat().st_mtime, f.stat().st_size, f) for f in self.folder.glob("*.png")), reverse=True)
        total = 0
        for _, size, file in files:
            total += size
            if total > CACHE_LIMIT:
                file.unlink(missing_ok=True)


class Pictures:
    """Puts thumbnails on icons in the window. Pictures already seen appear at once."""
    remembered = 400
    downloads = 3

    def __init__(self, service, local, folder=None):
        """local(file) gives its path on this computer, or None when it's only in iCloud."""
        self.service, self.local = service, local
        self.maker = Thumbnailer(folder or Path(GLib.get_user_cache_dir()) / "icloud-sync" / "thumbnails",
                                 load=Gdk.Texture.new_from_filename)
        self._seen, self._wanted, self._running, self._looking = OrderedDict(), [], 0, False

    @staticmethod
    def _version(file):
        return f"{file.data['size']} {file.data['modified']}"

    def ready(self, file):
        """The picture if it's in memory."""
        key = (file.path, self._version(file))
        if key in self._seen:
            self._seen.move_to_end(key)
        return self._seen.get(key)

    def show(self, image, file, icon):
        """Show icon now, and the picture as soon as there is one."""
        self.forget(image)
        texture = self.ready(file)
        image.set_from_paintable(texture or icon)
        if texture:
            return
        version = self._version(file)

        def done(result):
            image.ticket = None
            if result:
                self._seen[(file.path, version)] = result
                while len(self._seen) > self.remembered:
                    self._seen.popitem(last=False)
                image.set_from_paintable(result)
        image.ticket = [file, version, done, None]
        self._wanted.append((image, image.ticket))
        self.look()

    def forget(self, image):
        ticket = getattr(image, "ticket", None)
        if ticket:
            self._wanted = [w for w in self._wanted if w[1] is not ticket]
            self.maker.cancel(ticket)
            image.ticket = None

    def look(self):
        """Start on what's on screen, shortly. Called when files appear, and on scrolling."""
        if not self._looking and self._wanted:
            self._looking = True
            GLib.timeout_add(30, self._start)

    @staticmethod
    def _near_screen(image):
        """Lists prepare many rows nobody has scrolled to, and hidden views prepare theirs too."""
        view = image.get_ancestor(Gtk.ScrolledWindow)
        if not view or not image.get_mapped():
            return False
        known, box = image.compute_bounds(view)
        height = view.get_height()
        return known and -height < box.get_y() < 2 * height

    def _start(self):
        self._looking = False
        waiting = []
        for want in reversed(self._wanted):     # the maker takes the last one first, so end with the top one
            image, ticket = want
            file, version = ticket[:2]
            if not self._near_screen(image):
                waiting.append(want)
                continue
            here = self.local(file)
            ticket[3] = here or f"icloud:{file.path}"
            if here or self.maker.saved(ticket[3], version)[1]:
                ticket[0] = here or ""
                self.maker.enqueue(ticket)
            elif file.data["size"] <= FETCH_LIMIT:
                if self._running < self.downloads:
                    self._fetch(ticket)
                else:
                    waiting.append(want)
        self._wanted = waiting[::-1]
        return False

    def _fetch(self, ticket):
        self._running += 1

        def arrived(result):
            self._running -= 1
            if ticket[2]:       # still on screen
                ticket[0] = result["path"]
                self.maker.enqueue(ticket)
            self.look()

        def failed(_message, _kind):
            self._running -= 1
            self.look()
        file = ticket[0]
        self.service.call("fetch", file.path, file.data["size"], file.data["modified"], done=arrived, failed=failed)
