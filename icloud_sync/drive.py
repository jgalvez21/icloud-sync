"""Browse and change files anywhere in iCloud Drive."""
import hashlib, json, os, shutil, tempfile, threading, time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from .errors import ErrorKind, RcloneError

@dataclass(frozen=True)
class Item:
    path: str
    name: str
    is_dir: bool
    size: int
    modified: datetime

@dataclass(frozen=True)
class Listing:
    items: list
    stale: bool

def _item(raw, folder=""):
    path = f"{folder}/{raw['Path']}" if folder and not raw["Path"].startswith(folder + "/") else raw["Path"]
    return Item(path, raw["Name"], raw["IsDir"], raw["Size"], datetime.fromisoformat(raw["ModTime"]))

def _sorted(items):
    return sorted(items, key=lambda i: (not i.is_dir, i.name.casefold(), i.name))

def clean(path):
    parts = [p for p in str(path).split("/") if p not in ("", ".")]
    if ".." in parts:
        raise ValueError("Paths can't contain '..'")
    return "/".join(parts)

def split(path):
    folder, _, name = clean(path).rpartition("/")
    return folder, name

class Drive:
    cache_limit = 2 * 1024 ** 3
    index_seconds = 600

    def __init__(self, rc, remote, cache_dir):
        self.rc, self.remote = rc, remote
        self.cache_dir = Path(cache_dir)
        self._index = None
        self._cache_lock, self._search_lock = threading.Lock(), threading.Lock()

    def _fs(self, path=""):
        if not path:
            return self.remote
        return self.remote + ("" if self.remote.endswith(":") else "/") + path

    def _raw(self, path, **opt):
        raw = self.rc.call("operations/list", {"fs": self.remote, "remote": path, "opt": opt})
        return raw.get("list") or []

    def _listing_file(self, path):
        key = hashlib.sha256(f"{self.remote}\0{path}".encode()).hexdigest()
        return self.cache_dir / "listings" / f"{key}.json"

    def list(self, path=""):
        path = clean(path)
        saved = self._listing_file(path)
        try:
            raw = self._raw(path)
        except RcloneError as e:
            if e.kind not in (ErrorKind.OFFLINE, ErrorKind.AUTH) or not saved.exists():
                raise
            return Listing(_sorted(_item(r) for r in json.loads(saved.read_text())), True)
        saved.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        part = saved.with_suffix(f".{threading.get_ident()}.part")
        part.write_text(json.dumps(raw))
        part.replace(saved)
        return Listing(_sorted(_item(r) for r in raw), False)

    def saved(self, path=""):
        """The folder as it was last seen, at once. None if it hasn't been opened before."""
        try:
            raw = json.loads(self._listing_file(clean(path)).read_text())
        except (OSError, ValueError):
            return None
        return Listing(_sorted(_item(r) for r in raw), True)

    def search(self, text):
        """Names anywhere in iCloud. The first search walks every folder, so its index is kept briefly."""
        with self._search_lock:     # typing must not start several walks
            index = self._index
            if not index or time.monotonic() - index[0] > self.index_seconds:
                raw = self.rc.call("operations/list", {"fs": self.remote, "remote": "", "opt": {"recurse": True}}, timeout=3600)
                index = self._index = (time.monotonic(), [_item(r) for r in raw.get("list") or []])
        text = text.casefold()
        return _sorted(i for i in index[1] if text in i.name.casefold())

    def _stat(self, path):
        raw = self.rc.call("operations/stat", {"fs": self.remote, "remote": path}).get("item")
        if not raw:
            raise FileNotFoundError(path)
        return _item(raw, split(path)[0])

    def _require_free(self, path, ignoring=None):
        """iCloud ignores case in names, so 'A.txt' blocks 'a.txt'."""
        folder, name = split(path)
        for raw in self._raw(folder):
            if raw["Name"].casefold() == name.casefold() and clean(raw["Path"]) != ignoring:
                raise FileExistsError(name)

    def open_copy(self, path, item=None):
        """item, when the caller already has it from a listing, saves asking iCloud again."""
        path = clean(path)
        item = item or self._stat(path)
        if item.is_dir:
            raise IsADirectoryError(path)
        key = hashlib.sha256(f"{self.remote}\0{path}\0{item.size}\0{item.modified}".encode()).hexdigest()[:24]
        folder = self.cache_dir / "files" / key
        target = folder / item.name
        with self._cache_lock:
            if target.exists():
                os.utime(folder)
                return target
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.TemporaryDirectory(dir=self.cache_dir) as tmp:
            self._download(path, Path(tmp))
            part = Path(tmp) / item.name
            part.chmod(0o444)
            with self._cache_lock:
                part.replace(target)
        self._trim(keep=folder)
        return target

    def _download(self, path, folder):
        self.rc.call("operations/copyfile", {"srcFs": self.remote, "srcRemote": path,
                                             "dstFs": str(folder), "dstRemote": split(path)[1]}, timeout=3600)

    def _trim(self, keep):
        with self._cache_lock:
            folders = [f for f in (self.cache_dir / "files").iterdir() if f.is_dir()]
            size = {f: sum(p.stat().st_size for p in f.iterdir()) for f in folders}
            total = sum(size.values())
            for f in sorted(folders, key=lambda f: f.stat().st_mtime):
                if total <= self.cache_limit:
                    break
                if f != keep:
                    shutil.rmtree(f, ignore_errors=True)
                    total -= size[f]

    def save_copy(self, path, dest):
        dest = Path(dest)
        source = self.open_copy(path)
        with open(source, "rb") as src, open(dest, "xb") as out:
            shutil.copyfileobj(src, out)

    def upload(self, src, folder):
        src = Path(src)
        target = clean(f"{folder}/{src.name}")
        self._require_free(target)
        if src.is_dir():
            self.rc.call("sync/copy", {"srcFs": str(src), "dstFs": self._fs(target), "createEmptySrcDirs": True})
        else:
            self.rc.call("operations/copyfile", {"srcFs": str(src.parent), "srcRemote": src.name,
                                                 "dstFs": self.remote, "dstRemote": target}, timeout=3600)
        self._index = None

    def mkdir(self, path):
        path = clean(path)
        self._require_free(path)
        self.rc.call("operations/mkdir", {"fs": self.remote, "remote": path})
        self._index = None

    def move(self, src, dst):
        src, dst = clean(src), clean(dst)
        if not src or not dst:
            raise ValueError("Can't move iCloud Drive itself")
        if src == dst:
            return
        if dst.startswith(src + "/"):
            raise ValueError("A folder can't be moved into itself")
        is_dir = self._stat(src).is_dir
        self._require_free(dst, ignoring=src)
        if src.casefold() == dst.casefold():
            step = f"{dst}.renaming-{os.getpid()}"
            self._move(src, step, is_dir)
            try:
                self._move(step, dst, is_dir)
            except RcloneError:
                self._move(step, src, is_dir)
                raise
        else:
            self._move(src, dst, is_dir)
        self._index = None

    def _move(self, src, dst, is_dir):
        if is_dir:
            self.rc.call("sync/move", {"srcFs": self._fs(src), "dstFs": self._fs(dst),
                                       "createEmptySrcDirs": True, "deleteEmptySrcDirs": True})
        else:
            self.rc.call("operations/movefile", {"srcFs": self.remote, "srcRemote": src,
                                                 "dstFs": self.remote, "dstRemote": dst})

    def trash(self, path, is_dir):
        path = clean(path)
        if not path:
            raise ValueError("Can't delete iCloud Drive itself")
        self.rc.call("operations/purge" if is_dir else "operations/deletefile",
                     {"fs": self.remote, "remote": path})
        self._index = None
