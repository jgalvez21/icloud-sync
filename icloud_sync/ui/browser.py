"""The file area: icons, list and columns."""
from datetime import datetime
from pathlib import Path
from . import dragout
from .thumbnails import Pictures
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Graphene, Gsk, Gtk, Pango

ICONS = Path(__file__).parent / "icons"
KINDS = {"pdf": "pdf", **dict.fromkeys("jpg jpeg png gif webp heic heif svg bmp tif tiff".split(), "image"),
         **dict.fromkeys("txt md rtf doc docx odt pages log csv".split(), "text"),
         **dict.fromkeys("xls xlsx ods numbers".split(), "sheet"),
         **dict.fromkeys("mp3 m4a wav flac ogg aac aiff".split(), "audio"),
         **dict.fromkeys("mov mp4 mkv webm avi m4v".split(), "video"),
         **dict.fromkeys("zip gz xz 7z rar tar bz2 dmg".split(), "archive")}
STATUS = {name: (f"ics-{name}-symbolic", text) for name, text in (
    ("synced", "Synced"), ("waiting", "Waiting"), ("syncing", "Syncing"), ("cloud", "In iCloud"), ("problem", "Can't sync"))}
_textures = {}


class File(GObject.Object):
    __gsignals__ = {"changed": (GObject.SignalFlags.RUN_FIRST, None, ())}

    def __init__(self, data):
        super().__init__()
        self.data = data
        self.path, self.name, self.is_dir = data["path"], data["name"], data["is_dir"]


def update(store, items):
    """Change only what's different, so scrolling, selection and thumbnails stay put."""
    old = [store.get_item(n) for n in range(store.get_n_items())]
    known = {f.path: f for f in old}
    files = []
    for data in items:
        file = known.get(data["path"])
        if file is None or file.is_dir != data["is_dir"]:
            file = File(data)
        elif file.data != data:
            file.data = data
            file.emit("changed")
        files.append(file)
    start = 0
    while start < min(len(old), len(files)) and old[start] is files[start]:
        start += 1
    end = 0
    while end < min(len(old), len(files)) - start and old[-1 - end] is files[-1 - end]:
        end += 1
    if start + end < max(len(old), len(files)):
        store.splice(start, len(old) - start - end, files[start:len(files) - end])


def extension(name):
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def kind(file):
    return "folder" if file.is_dir else KINDS.get(extension(file.name), "file")


def texture(name):
    if name not in _textures:
        _textures[name] = Gdk.Texture.new_from_filename(str(ICONS / f"{name}.svg"))
    return _textures[name]


def when(iso):
    t = datetime.fromisoformat(iso).astimezone()
    days = (datetime.now().astimezone().date() - t.date()).days
    return f"Today, {t:%H:%M}" if days == 0 else f"Yesterday, {t:%H:%M}" if days == 1 else f"{t.day} {t:%b %Y}"


def size(file):
    return "—" if file.is_dir else GLib.format_size(max(0, file.data["size"]))


def stripe(widget):
    """Shades every other row of the list. By position, not CSS's nth-child: rows are reused while scrolling.
    Only for a row on screen: before that GTK doesn't own it yet, and asking for it from Python would free it."""
    if not widget.get_mapped():
        return
    row = widget
    while row and row.get_css_name() != "row":
        row = row.get_parent()
    if row:
        (row.add_css_class if widget.cell.get_position() % 2 else row.remove_css_class)("striped")


class Browser(Gtk.Stack):
    """`actions` is the window: it opens, moves and uploads."""

    def __init__(self, actions):
        super().__init__(hexpand=True, vexpand=True)
        self.add_css_class("files")
        self.actions, self.folder, self.columns, self.place = actions, "", [], None
        self.pictures = Pictures(actions.service, actions.local_path)
        self.store = Gio.ListStore(item_type=File)
        # Click, Ctrl+click and Shift+click pick one or many, and dragging from empty space draws a box (see _box_*).
        self.selection = Gtk.MultiSelection(model=self.store)
        self.selection.connect("selection-changed", lambda *_: actions.selection_changed())

        grid = BoxedGrid(factory=self._factory(self._tile, self._fill_tile), min_columns=2, max_columns=12)
        grid.connect("activate", self._activated)
        self._add(grid, "icons")

        table = BoxedTable()
        table.add_css_class("file-table")
        table.append_column(Gtk.ColumnViewColumn(title="Name", expand=True, resizable=True,
                                                 factory=self._factory(self._row, self._fill_row)))
        for title, text in (("Date modified", lambda f: when(f.data["modified"])), ("Size", size),
                            ("Status", lambda f: STATUS[f.data["status"]][1])):
            fill = lambda cell, file, text=text: cell.set_label(text(file))
            table.append_column(Gtk.ColumnViewColumn(title=title, resizable=True, fixed_width=130,
                                                     factory=self._factory(self._cell, fill)))
        table.connect("activate", self._activated)
        self._add(table, "list")

        self.miller = Gtk.Box()
        self._add(self.miller, "columns")
        self._views = {"icons": grid, "list": table}
        self._box = None
        for view in self._views.values():
            # Seen before the items (so in the capture phase): a press on empty space is ours, not the item around it.
            drag = Gtk.GestureDrag(button=1, propagation_phase=Gtk.PropagationPhase.CAPTURE)
            drag.connect("drag-begin", lambda g, x, y, view=view: self._box_begin(view, x, y, g.get_current_event_state(), g))
            drag.connect("drag-update", lambda g, dx, dy, view=view: self._box_update(view, *[a + b for a, b in zip(g.get_start_point()[1:], (dx, dy))]))
            drag.connect("drag-end", lambda g, *_, view=view: self._box_end(view))
            view.add_controller(drag)
        self.connect("notify::visible-child", self._view_changed)
        self._view_changed()

        menu = Gtk.GestureClick(button=3)
        menu.connect("pressed", lambda _g, _n, x, y: actions.show_menu(self, x, y))
        self.add_controller(menu)

    def _view_changed(self, *_):
        """Only the view on screen is filled in. Doing all three makes big folders slow to open."""
        shown = self.get_visible_child_name()
        for name, view in self._views.items():
            model = self.selection if name == shown else None
            if view.get_model() is not model:
                view.set_model(model)
        self._drop_columns(0)
        if shown == "columns":
            self._add_column([f.data for f in self.store], self.folder)

    def _add(self, view, name):
        self.add_named(self._scrolling(Gtk.ScrolledWindow(child=view, vexpand=True)), name)

    def _scrolling(self, window):
        window.get_vadjustment().connect("value-changed", lambda _: self.pictures.look())
        window.connect("map", lambda _: self.pictures.look())
        return window

    def _activated(self, _view, position):
        self.actions.open(self.store.get_item(position))

    def _factory(self, make, fill):
        factory = Gtk.SignalListItemFactory()

        def setup(_factory, cell):
            widget = make()
            widget.cell = cell
            cell.set_child(widget)
            self._connect_item(widget, cell)
            if widget.has_css_class("file-row"):
                cell.connect("notify::position", lambda *_: GLib.idle_add(stripe, widget, priority=GLib.PRIORITY_HIGH_IDLE))
                widget.connect("map", stripe)
        factory.connect("setup", setup)

        def bind(_factory, cell):
            widget, file = cell.get_child(), cell.get_item()
            fill(widget, file)
            widget.watching = file, file.connect("changed", lambda _: fill(widget, file))

        def unbind(_factory, cell):
            widget = cell.get_child()
            file, number = widget.watching
            file.disconnect(number)
            if isinstance(widget, Gtk.Box):
                self.pictures.forget(widget.get_first_child())
        factory.connect("bind", bind)
        factory.connect("unbind", unbind)
        return factory

    def _connect_item(self, widget, cell):
        def menu(gesture, _n, x, y):
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            column = next((c for c in self.columns if c.owns(cell.get_item())), None)
            if column and self.get_visible_child_name() == "columns":
                column.selection.set_selected(cell.get_position())
            elif not self.selection.is_selected(cell.get_position()):    # keep a group picked by the user
                self.selection.select_item(cell.get_position(), True)
            self.actions.show_menu(widget, x, y)
        click = Gtk.GestureClick(button=3)
        click.connect("pressed", menu)
        widget.add_controller(click)

        def prepare(source, _x, _y):
            file = cell.get_item()
            source.set_icon(texture(kind(file)), 16, 16)
            what, self._copies = dragout.provider(self.dragging(file), self.actions.local_path, self.actions.drag_failed)
            return what

        def cancelled(_source, _drag, why):
            if self._copies:
                self._copies.drop()
            if why == Gdk.DragCancelReason.NO_TARGET and cell.get_item():
                self.actions.not_dropped(self.dragging(cell.get_item()))
            return False
        drag = Gtk.DragSource(actions=Gdk.DragAction.MOVE | Gdk.DragAction.COPY)
        drag.connect("prepare", prepare)
        drag.connect("drag-cancel", cancelled)
        widget.add_controller(drag)

        def dropped(target, items, _x, _y):
            self.actions.move_into(items.paths, cell.get_item().path, copy=wants_copy(target))
            return True
        a_folder = lambda: cell.get_item() and cell.get_item().is_dir
        widget.add_controller(drop_target(a_folder, dropped))
        widget.add_controller(files_target(a_folder, lambda paths: self.actions.upload(paths, cell.get_item().path)))

    def _picture(self, image, file):
        icon = texture(kind(file))
        if kind(file) in ("image", "pdf"):
            self.pictures.show(image, file, icon)
        else:
            image.set_from_paintable(icon)

    def _tile(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, width_request=112,
                      halign=Gtk.Align.CENTER, valign=Gtk.Align.START, css_classes=["tile"])
        box.append(Gtk.Image(pixel_size=64, halign=Gtk.Align.CENTER, css_classes=["picture"]))
        box.append(Gtk.Label(ellipsize=Pango.EllipsizeMode.MIDDLE, lines=2, wrap=True,
                             wrap_mode=Pango.WrapMode.WORD_CHAR, max_width_chars=14,
                             justify=Gtk.Justification.CENTER, halign=Gtk.Align.CENTER, css_classes=["name"]))
        status = Gtk.Box(spacing=4, halign=Gtk.Align.CENTER)
        status.append(Gtk.Image(pixel_size=11))
        status.append(Gtk.Label())
        box.append(status)
        return box

    def _fill_tile(self, box, file):
        picture = box.get_first_child()
        name = picture.get_next_sibling()
        status = name.get_next_sibling()
        self._picture(picture, file)
        name.set_label(file.name)
        icon, text = STATUS[file.data["status"]]
        status.get_first_child().set_from_icon_name(icon)
        status.get_last_child().set_label(text)
        status.set_css_classes(["dim", "small", "status-" + file.data["status"]])
        box.set_tooltip_text(file.name)

    def _row(self):
        box = Gtk.Box(spacing=8, css_classes=["file-row"])
        box.append(Gtk.Image(pixel_size=20))
        box.append(Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.MIDDLE))
        return box

    def _fill_row(self, box, file):
        self._picture(box.get_first_child(), file)
        box.get_last_child().set_label(file.name)
        box.set_tooltip_text(STATUS[file.data["status"]][1])

    def _cell(self):
        return Gtk.Label(xalign=0, css_classes=["dim"])

    def show_items(self, items, folder, place=None):
        """place says which screen this is. Showing the same one again only updates what changed."""
        again, self.place, self.folder = place is not None and place == self.place, place, folder
        update(self.store, items)
        if again:
            if self.columns:
                self.columns[0].show(items)
            for column in self.columns[1:]:
                self._refresh(column)
            return
        self.selection.unselect_all()
        for page in self.get_pages():
            page.get_child().get_vadjustment().set_value(0)
        self._drop_columns(0)
        if self.get_visible_child_name() == "columns":
            self._add_column(items, folder)

    def _refresh(self, column):
        def loaded(listing):
            if column in self.columns:
                column.show(listing["items"])
        self.actions.service.call("list", column.path, done=loaded)

    def _drop_columns(self, count):
        while len(self.columns) > count:
            self.miller.remove(self.columns.pop().widget)

    def _add_column(self, items, path):
        column = Column(self, items, len(self.columns), path)
        self.columns.append(column)
        self.miller.append(column.widget)

    def column_selected(self, column, file):
        self._drop_columns(column.index + 1)
        self.actions.selection_changed()
        if not file or not file.is_dir:
            return

        def loaded(listing):
            if listing and column in self.columns and column.selected() is file:
                after = self.columns[column.index + 1:]
                if after:
                    after[0].show(listing["items"])
                else:
                    self._add_column(listing["items"], file.path)
        if not self.actions.local_path(file):
            self.actions.service.call("peek", file.path, done=loaded)
        self.actions.service.call("list", file.path, done=loaded, failed=lambda m, _k: self.actions.toast(m))

    def chosen(self):
        """Everything picked, in the order shown."""
        if self.get_visible_child_name() == "columns":
            return [f for f in [self.selected()] if f]
        picked = self.selection.get_selection()
        return [self.store.get_item(picked.get_nth(i)) for i in range(picked.get_size())]

    def selected(self):
        """The one item picked, or the first of several."""
        if self.get_visible_child_name() == "columns":
            return next((c.selected() for c in reversed(self.columns) if c.selected()), None)
        picked = self.selection.get_selection()
        return self.store.get_item(picked.get_nth(0)) if picked.get_size() else None

    def dragging(self, file):
        """Dragging one of the picked items takes them all along; any other item goes alone."""
        chosen = self.chosen()
        return chosen if file in chosen else [file]

    # --- the selection box, as in Finder: it starts on empty space (an item's icon or name drags the item
    # instead) and picks what its icon or name touches, not the whole cell around it. Ctrl or Shift adds to
    # what's picked; a plain click on empty space lets go of it.

    def _box_begin(self, view, x, y, state=0, gesture=None):
        if self._on_item(view, x, y):
            if gesture:
                gesture.set_state(Gtk.EventSequenceState.DENIED)      # the item's own dragging and clicking
            return
        if gesture:
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)        # or the cell around the gap gets picked
        view.grab_focus()                                             # so Ctrl+A, C and V still reach the files
        adding = state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK)
        if not adding:
            self.selection.unselect_all()
        self._box = {"start": (x, y + view.get_vadjustment().get_value()), "drawn": False,
                     "base": self.selection.get_selection().copy() if adding else Gtk.Bitset.new_empty()}

    def _box_update(self, view, x, y):
        box = self._box
        if not box:
            return
        scrolled = view.get_vadjustment().get_value()
        sx, sy = box["start"][0], box["start"][1] - scrolled
        if not box["drawn"] and abs(x - sx) + abs(y - sy) < 4:
            return
        box["drawn"] = True
        rect = Graphene.Rect().init(min(sx, x), min(sy, y), abs(x - sx), abs(y - sy))
        view.box = rect
        view.queue_draw()
        picked = box["base"].copy()
        for position in self._touched(view, rect):
            picked.add(position)
        self.selection.set_selection(picked, Gtk.Bitset.new_range(0, self.store.get_n_items()))

    def _box_end(self, view):
        self._box, view.box = None, None
        view.queue_draw()

    def _touched(self, view, rect):
        """Positions of the items on screen whose icon or name the box touches."""
        found = []
        for widget in _walk(view):
            cell = getattr(widget, "cell", None)
            if cell is None or not widget.get_mapped() or cell.get_item() is None:
                continue
            for part in _parts(widget):
                ok, bounds = part.compute_bounds(view)
                if ok and bounds.intersection(rect)[0]:
                    found.append(cell.get_position())
                    break
        return found

    @staticmethod
    def _on_item(view, x, y):
        """Over an item's icon or name, as in Finder: the gaps around them are empty space, so the selection
        box can start there even in a full folder. The column titles count too: they never draw a box."""
        widget = view.pick(x, y, Gtk.PickFlags.DEFAULT)
        while widget and widget is not view:
            if widget.get_css_name() == "header":
                return True
            if widget.has_css_class("picture") or widget.has_css_class("name"):
                return True
            parent = widget.get_parent()
            if parent and parent.has_css_class("file-row"):
                if isinstance(widget, Gtk.Label):       # the name stretches across the row; only its text counts
                    ok, spot = view.compute_point(widget, Graphene.Point().init(x, y))
                    return ok and spot.x <= widget.get_layout().get_pixel_extents()[1].width + 6
                return True
            widget = parent
        return False

    def select_all(self):
        if self.get_visible_child_name() != "columns":
            self.selection.select_all()


def _walk(widget):
    yield widget
    child = widget.get_first_child()
    while child:
        yield from _walk(child)
        child = child.get_next_sibling()


def _parts(widget):
    """The parts of an item that count as the item: a tile's icon and name, a row's icon and the text of its name."""
    if widget.has_css_class("tile"):
        return [w for w in _walk(widget) if w.has_css_class("picture") or w.has_css_class("name")]
    if widget.has_css_class("file-row"):
        icon, name = widget.get_first_child(), widget.get_last_child()
        width = min(name.get_width(), name.get_layout().get_pixel_extents()[1].width + 6)   # its text, not the stretch
        return [icon, _Slice(name, width)]
    return []


class _Slice:
    """The left part of a widget, for hit testing."""
    def __init__(self, widget, width):
        self.widget, self.width = widget, width

    def compute_bounds(self, target):
        ok, bounds = self.widget.compute_bounds(target)
        if ok:
            bounds = Graphene.Rect().init(bounds.get_x(), bounds.get_y(), self.width, bounds.get_height())
        return ok, bounds


def _draw_box(view, snapshot):
    if view.box is None:
        return
    accent = Adw.StyleManager.get_default().get_accent_color_rgba()
    fill = Gdk.RGBA(); fill.red, fill.green, fill.blue, fill.alpha = accent.red, accent.green, accent.blue, .2
    box = view.box
    x, y, w, h = box.get_x(), box.get_y(), box.get_width(), box.get_height()
    snapshot.append_color(fill, Graphene.Rect().init(x, y, w, h))
    for edge in ((x, y, w, 1), (x, y + h - 1, w, 1), (x, y, 1, h), (x + w - 1, y, 1, h)):     # a thin outline
        snapshot.append_color(accent, Graphene.Rect().init(*edge))


class BoxedGrid(Gtk.GridView):
    box = None

    def do_snapshot(self, snapshot):
        Gtk.GridView.do_snapshot(self, snapshot)
        _draw_box(self, snapshot)


class BoxedTable(Gtk.ColumnView):
    box = None

    def do_snapshot(self, snapshot):
        Gtk.ColumnView.do_snapshot(self, snapshot)
        _draw_box(self, snapshot)


def wants_copy(target):
    """Ctrl while dropping copies instead of moving."""
    drop = target.get_current_drop()
    return bool(drop) and drop.get_actions() == Gdk.DragAction.COPY


def drop_target(allowed, dropped):
    """A place to drop items dragged from this window. It lights up while they're over it."""
    drop = Gtk.DropTarget.new(dragout.Items, Gdk.DragAction.MOVE | Gdk.DragAction.COPY)
    # get_drag() is only set for drags that started in this app.
    drop.connect("accept", lambda _t, d: bool(d.get_drag() and allowed()))
    moving = lambda t, *_: Gdk.DragAction.COPY if t.get_current_event_state() & Gdk.ModifierType.CONTROL_MASK else Gdk.DragAction.MOVE
    drop.connect("enter", moving)
    drop.connect("motion", moving)
    drop.connect("drop", dropped)
    return drop


def files_target(allowed, dropped):
    """A place to drop files from other apps, such as Ubuntu's Files. They're copied in; the originals stay.
    dropped(paths) gets them. Where one place is inside another, the inner one has the first say."""
    drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
    drop.connect("accept", lambda _t, d: bool(not d.get_drag() and d.get_formats().contain_gtype(Gdk.FileList) and allowed()))

    def take(_target, files, _x, _y):
        paths = [f.get_path() for f in files.get_files() if f.get_path()]      # none for a phone or a web address
        if paths:
            dropped(paths)
        return bool(paths)
    drop.connect("drop", take)
    return drop


class Column:
    """One column of the columns view."""

    def __init__(self, browser, items, index, path):
        self.index, self.path, self.store = index, path, Gio.ListStore(item_type=File)
        self.show(items)
        self.selection = Gtk.SingleSelection(autoselect=False, can_unselect=True)
        self.selection.set_model(self.store)    # after autoselect is off, or the first item starts out selected
        self.selection.connect("notify::selected-item", lambda *_: browser.column_selected(self, self.selected()))

        def activated(_view, position):
            file = self.store.get_item(position)
            if not file.is_dir:
                browser.actions.open(file)
        view = Gtk.ListView(model=self.selection, factory=browser._factory(browser._row, browser._fill_row))
        view.connect("activate", activated)
        self.widget = Gtk.ScrolledWindow(child=view, width_request=230, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                         css_classes=["miller", "miller-column"])
        browser._scrolling(self.widget)
        self.widget.add_controller(files_target(lambda: browser.actions.mode == "folder", lambda paths: browser.actions.upload(paths, path)))

    def show(self, items):
        update(self.store, items)

    def owns(self, file):
        return file is not None and self.store.find(file)[0]

    def selected(self):
        return self.selection.get_selected_item()
