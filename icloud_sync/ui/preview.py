"""Quick Look: press Space to see a file without opening it."""
import threading
from gi.repository import Adw, Gdk, GLib, Gtk
from .browser import KINDS, extension, kind, size, texture, when
from .thumbnails import load_picture, pdf_page

TEXT_LIMIT = 1024 * 1024
PHOTO_LIMIT = 2400
PAGES = 30
TEXT = set("txt md log csv json xml yml yaml py js ts css html sh ini conf toml c h rs go java rb".split())


def can_preview(name):
    return extension(name) in TEXT or KINDS.get(extension(name)) in ("image", "pdf")


def _text(path):
    with open(path, "rb") as f:
        data = f.read(TEXT_LIMIT + 1)
    text = data[:TEXT_LIMIT].decode("utf-8", "replace").replace("\0", "\ufffd")
    if len(data) > TEXT_LIMIT:
        text += "\n\n(Only the first 1 MB is shown.)"
    view = Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                        css_classes=["preview-text"])
    view.get_buffer().set_text(text)
    return view


def _photo(path):
    p = load_picture(path, PHOTO_LIMIT)
    kind = Gdk.MemoryFormat.R8G8B8A8 if p.get_has_alpha() else Gdk.MemoryFormat.R8G8B8
    return Gdk.MemoryTexture.new(p.get_width(), p.get_height(), kind, p.read_pixel_bytes(), p.get_rowstride())


class Preview(Adw.Window):
    def __init__(self, parent, service, file, open_file):
        super().__init__(transient_for=parent, default_width=720, default_height=560, title=file.name)
        self.file, self.pages, self.closed = file, None, False
        self.connect("close-request", self._closing)
        bar = Adw.HeaderBar(decoration_layout=":close")
        opener = Gtk.Button(label="Open")
        opener.connect("clicked", lambda _: (self.close(), open_file(file)))
        bar.pack_end(opener)
        self.body = Adw.Bin(vexpand=True)
        view = Adw.ToolbarView(content=self.body)
        view.add_top_bar(bar)
        self.set_content(view)
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._key)
        self.add_controller(keys)
        if file.is_dir or not can_preview(file.name):
            self._details()
        else:
            small = parent.browser.pictures.ready(file)     # something to look at straight away
            self.body.set_child(self._picture(small) if small else Adw.Spinner())
            service.call("open", file.path, done=self._show, failed=lambda message, _k: self._details(message))

    def _key(self, _controller, key, _code, _state):
        if key in (Gdk.KEY_space, Gdk.KEY_Escape):
            self.close()
            return True
        return False

    def _closing(self, _window):
        self.closed = True
        return False

    @staticmethod
    def _picture(paintable):
        return Gtk.Picture(paintable=paintable, content_fit=Gtk.ContentFit.CONTAIN, hexpand=True, vexpand=True)

    def _show(self, result):
        if self.closed:
            return
        path, name = result["path"], self.file.name
        if extension(name) == "pdf":
            threading.Thread(target=self._draw_pages, args=(path,), daemon=True).start()
        elif KINDS.get(extension(name)) == "image":
            threading.Thread(target=self._draw_photo, args=(path,), daemon=True).start()
        else:
            try:
                self.body.set_child(Gtk.ScrolledWindow(child=_text(path)))
            except OSError:
                self._no_preview()

    def _later(self, run, *args):
        """From a drawing thread: run this in the window, unless it has been closed."""
        GLib.idle_add(lambda: None if self.closed else run(*args) and None)

    def _draw_photo(self, path):
        try:
            photo = _photo(path)
        except (GLib.Error, OSError, TypeError, AttributeError):
            return self._later(self._no_preview)
        self._later(lambda: self.body.set_child(self._picture(photo)))

    def _draw_pages(self, path):
        for number in range(1, PAGES + 1):
            data = None if self.closed else pdf_page(path, number, "-scale-to-x", 960, "-scale-to-y", -1)
            if not data:
                break
            self._later(self._add_page, Gdk.Texture.new_from_bytes(GLib.Bytes.new(data)))
        else:
            self._later(lambda: self.pages.append(Gtk.Label(label="Open the file to see the rest.", margin_bottom=16)))
        if number == 1:
            self._later(self._no_preview)

    def _add_page(self, page):
        if self.pages is None:
            self.pages = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            self.body.set_child(Gtk.ScrolledWindow(child=Adw.Clamp(child=self.pages, maximum_size=700)))
        self.pages.append(Gtk.Picture(paintable=page, can_shrink=True))

    def _no_preview(self):
        self._details("There's no preview for this file.")

    def _details(self, problem=""):
        f = self.file
        about = when(f.data["modified"]) if f.is_dir else f"{size(f)}, {when(f.data['modified'])}"
        self.body.set_child(Adw.StatusPage(paintable=texture(kind(f)), title=GLib.markup_escape_text(f.name),
                                           description=GLib.markup_escape_text(problem or about)))
