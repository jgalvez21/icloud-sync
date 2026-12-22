"""A tree of iCloud Drive's folders with checkboxes, like choosing what to sync on a Mac.

Ticking a folder keeps it and everything in it. Unticking one folder inside a ticked one keeps its neighbours and
the files next to it, and the parent shows a dash: partly kept. One more box at the top is for the loose files in iCloud Drive itself.
"""
from gi.repository import Gio, GObject, Gtk

FILES = "\0files"       # the row for the files at the top; never a real path


class Node(GObject.Object):
    def __init__(self, path, name):
        super().__init__()
        self.path, self.name = path, name
        self.children = None        # a Gio.ListStore once listed
        self.names = None           # the folder names inside, once listed


class FolderPicker(Gtk.Box):
    def __init__(self, service, selection=None, changed=lambda: None):
        """selection: what's kept now (see selection.py), or None for nothing ticked yet."""
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.service, self.changed = service, changed
        self.chosen = set((selection or {}).get("folders") or [])
        self.files = bool((selection or {}).get("files"))
        self.loose = set((selection or {}).get("loose") or [])     # folders whose own files are kept
        self.nodes, self.checks = {}, {}        # path → Node, path → its checkbox while shown
        self.top = Gio.ListStore(item_type=Node)
        self.top.append(Node(FILES, "Files at the top of iCloud Drive"))
        self.tree = Gtk.TreeListModel.new(self.top, False, False, self._children)
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._setup)
        factory.connect("bind", self._bind)
        factory.connect("unbind", lambda _f, cell: self.checks.pop(cell.node_path, None))
        self.view = Gtk.ListView(model=Gtk.NoSelection(model=self.tree), factory=factory, css_classes=["navigation-sidebar"])
        self.view.set_vexpand(True)
        frame = Gtk.ScrolledWindow(child=self.view, min_content_height=280, max_content_height=360,
                                   propagate_natural_height=True, css_classes=["card"])
        self.append(frame)
        self._load(None)

    # --- folders, listed as they're opened

    def _load(self, node):
        path = node.path if node else ""

        def listed(listing):
            names = sorted((i["name"] for i in listing["items"] if i["is_dir"]), key=str.casefold)
            store = node.children if node else self.top
            for name in names:
                child = Node(f"{path}/{name}".lstrip("/"), name)
                self.nodes[child.path] = child
                store.append(child)
            if node:
                node.names = names
            self.loaded(path)
        self.service.call("list", path, done=listed, failed=lambda *_: None)

    def loaded(self, path):
        """Called when a folder's contents arrive. Tests wait on it."""

    def _children(self, node):
        if node.path == FILES:
            return None
        if node.children is None:
            node.children = Gio.ListStore(item_type=Node)
            self._load(node)
        return node.children

    def _setup(self, _factory, cell):
        expander = Gtk.TreeExpander()
        line = Gtk.Box(spacing=8)
        check = Gtk.CheckButton()
        line.append(check)
        line.append(Gtk.Image())
        line.append(Gtk.Label(xalign=0, hexpand=True, ellipsize=3))
        expander.set_child(line)
        cell.set_child(expander)
        cell.check = check
        check.connect("toggled", lambda c: self._toggled(cell, c))

    def _bind(self, _factory, cell):
        row = cell.get_item()
        node = row.get_item()
        expander = cell.get_child()
        expander.set_list_row(row)
        expander.set_hide_expander(node.path == FILES)
        line = expander.get_child()
        icon, text = line.get_first_child().get_next_sibling(), line.get_last_child()
        icon.set_from_icon_name("ics-document-symbolic" if node.path == FILES else "ics-folder-symbolic")
        text.set_label(node.name)
        cell.node_path = node.path
        self.checks[node.path] = cell.check
        self._show(node.path)

    # --- ticking

    def state(self, path):
        """'on', 'off' or 'some'."""
        if path == FILES:
            return "on" if self.files else "off"
        if any(path == c or path.startswith(c + "/") for c in self.chosen):
            return "on"
        inside = any(c.startswith(path + "/") for c in [*self.chosen, *self.loose])
        return "some" if inside or path in self.loose else "off"

    def _show(self, path):
        check = self.checks.get(path)
        if check is None:
            return
        state = self.state(path)
        check.updating = True
        check.set_inconsistent(state == "some")
        check.set_active(state == "on")
        check.updating = False

    def _toggled(self, cell, check):
        if getattr(check, "updating", False):
            return
        self.toggle(cell.node_path)

    def toggle(self, path):
        if path == FILES:
            self.files = not self.files
        elif self.state(path) == "on":
            self._untick(path)
        else:
            self.chosen = {c for c in self.chosen if not c.startswith(path + "/")} | {path}
            self.loose = {c for c in self.loose if c != path and not c.startswith(path + "/")}
        for shown in list(self.checks):
            self._show(shown)
        self.changed()

    def _untick(self, path):
        if path in self.chosen:
            self.chosen.discard(path)
            return
        # A folder inside a ticked one: keep its neighbours at each level down from the ticked one.
        above = next(c for c in self.chosen if path.startswith(c + "/"))
        self.chosen.discard(above)
        parts, place = path.split("/"), above
        for depth in range(above.count("/") + 1, len(parts)):
            self.loose.add(place)
            node = self.nodes.get(place)
            for name in (node.names or []) if node else []:
                if name != parts[depth]:
                    self.chosen.add(f"{place}/{name}")
            place = f"{place}/{parts[depth]}"

    def selection(self):
        return {"folders": sorted(self.chosen, key=str.casefold), "files": self.files,
                "loose": sorted(self.loose, key=str.casefold)}
