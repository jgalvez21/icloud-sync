"""Everything the app can do, without any desktop or D-Bus code."""
import os, re, shutil, threading, time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from .auth import SignIn
from .drive import Drive, Item, clean, split
from .errors import ErrorKind, RcloneError, explain
from .firstsync import is_empty, listing, preview
from . import selection as sel
from .reminders import days_left, due, expired_key
from .sync import PARTIAL, Scheduler, Syncer

REMOTE = "icloud"
SIGN_IN_LIMIT = 15 * 60
SPARE_BYTES = 1024 ** 3
_CONFLICT = re.compile(r" \(conflict from .+\)")
_DECISIONS = {ErrorKind.MASS_DELETE: "mass_delete", ErrorKind.NEEDS_RESYNC: "needs_resync"}

def _now():
    return datetime.now(timezone.utc)

def _inside(path, folder):
    return not folder or path == folder or path.startswith(folder + "/")

def _free(target):
    if os.path.lexists(target):
        raise FileExistsError(target.name)

class Core:
    def __init__(self, rc, settings, data_dir, machine, notify, online, base=REMOTE + ":",
                 changed=lambda: None, get_key=lambda create: None, playing=lambda: None):
        self.rc, self.settings, self.data, self.get_key = rc, settings, Path(data_dir), get_key
        self.base, self.machine, self.notify, self.online, self.changed = base, machine, notify, online, changed
        self.drive = Drive(rc, base, self.data / "opened")
        self.sign_in = SignIn(rc, REMOTE)
        self.scheduler = Scheduler(self._sync)
        if settings["paused"]:
            self.scheduler.pause()
        rc.on_auth = self._auth_error
        self.playing, self._game = playing, None      # playing() names a running game, or None
        rc.keep_going = lambda: self._disk_problem() or self._game_started()
        self._progress, self._samples, self._failures = None, [], 0
        self._suspect = self._auth_failed = self._syncing = False
        self._problem = None        # (state, message) from the last run
        self._pending = settings["pending"]     # a run the user chose: 'combine' (kept until done) or 'delete'
        self._can_delete, self._interrupted, self._recovered, self._count = True, False, None, (0, 0)
        self._signing_in = None
        self._work = threading.RLock()
        self._skipped = self.syncer.skipped() if self.syncer else []

    # --- status

    @property
    def syncer(self):
        if self.settings["sync_path"] is None:
            return None
        return Syncer(self.rc, self.settings["local_path"], self.drive._fs(self.settings["sync_path"]),
                      self.machine, self.data / "recovered", self.data / "sync", sel.rules(self.settings["selection"]))

    def status(self):
        signed_in = self.settings["signed_in"]
        state, message = self._problem or ("idle", "")
        if self.rc.config_pass is None:
            state, message = "keyring", ""
        elif not signed_in:
            state, message = "signed_out", ""
        elif self._auth_failed:
            state, message = "auth", "Your iCloud sign-in has ended."
        elif self.settings["sync_path"] is None:
            state, message = "no_folder", ""
        elif self._syncing:
            state, message = "syncing", ""
        elif state in ("mass_delete", "needs_resync"):
            pass
        elif self.settings["paused"]:
            state, message = "paused", ""
        elif self._game:
            state, message = "gaming", ""
        elif self._pending and not self._problem:
            state, message = "syncing", ""
        return {"state": state, "message": message,
                "days_left": days_left(datetime.fromisoformat(signed_in), _now()) if signed_in else None,
                "last_sync": self.settings["last_sync"], "conflicts": self._conflict_count(), "can_delete": self._can_delete,
                "recovered": str(self.data / "recovered"),
                "skipped": self._skipped, "progress": self._progress, "next_try": self._next_try(), "resumed": self._syncing and self._resumed,
                "sync_path": self.settings["sync_path"], "local_path": self.settings["local_path"],
                "selection": self.settings["selection"], "ignored": len(self.syncer.ignored_files()) if self.syncer else 0}

    @property
    def syncing(self):
        return self._syncing

    def _conflict_count(self):
        """Counting looks at every file, so the answer is reused for a few seconds."""
        if time.monotonic() - self._count[0] > 5 or not self._count[0]:
            self._count = (time.monotonic(), len(self.conflicts()))
        return self._count[1]

    # --- browsing. Paths are iCloud paths; those in the synced folder use the local files.

    def _local(self, path, is_dir=None):
        """Where an item is on this computer, if it's kept here. is_dir None: a folder if one is there."""
        root = self.settings["sync_path"]
        if root is None or not _inside(path, root):
            return None
        place = Path(self.settings["local_path"]) / path[len(root):].lstrip("/")
        chosen = self.settings["selection"]
        if chosen is not None and not sel.covers(chosen, path, place.is_dir() if is_dir is None else is_dir):
            return None
        return place

    def _protect(self, path):
        root, chosen = self.settings["sync_path"], self.settings["selection"]
        if not path or (root is not None and _inside(root, path)):
            raise ValueError("This folder is being synced, so it can't be moved, renamed or deleted here.")
        if chosen is not None and (path in chosen["folders"] or sel.partly(chosen, path)):
            raise ValueError("This folder is kept on this computer, so it can't be moved, renamed or deleted here. "
                             "Untick it first in Change synced files.")

    def _local_item(self, folder, entry):
        info = entry.stat(follow_symlinks=False)
        last = self.settings["last_sync"]
        fresh = not last or info.st_ctime > datetime.fromisoformat(last).timestamp()
        path = f"{folder}/{entry.name}".lstrip("/")
        root = self.settings["sync_path"]
        relative = path[len(root):].lstrip("/")
        status = "problem" if entry.is_symlink() or relative in self._skipped else "synced" if not fresh else \
            "syncing" if self._syncing else "waiting"
        return {"path": f"{folder}/{entry.name}".lstrip("/"), "name": entry.name, "is_dir": entry.is_dir(follow_symlinks=False),
                "size": info.st_size, "status": status,
                "modified": datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat()}

    def _cloud_item(self, item):
        return {"path": item.path, "name": item.name, "is_dir": item.is_dir, "size": item.size,
                "modified": item.modified.isoformat(),
                "status": "synced" if self._local(item.path, item.is_dir)
                          or (item.is_dir and sel.partly(self.settings["selection"], item.path)) else "cloud"}

    def list(self, path=""):
        path = clean(path)
        local = self._local(path, True)
        if local:
            with os.scandir(local) as entries:
                items = [self._local_item(path, e) for e in entries]
            items.sort(key=lambda i: (not i["is_dir"], i["name"].casefold(), i["name"]))
            return {"items": items, "stale": False}
        found = self.drive.list(path)
        items = [self._cloud_item(i) for i in found.items]
        chosen = self.settings["selection"]
        here = Path(self.settings["local_path"] or "/nonexistent") / path
        if chosen is not None and sel.partly(chosen, path) and here.is_dir():
            # What's kept here comes from this computer, so new files and their sync status show up.
            by_name = {i["name"]: n for n, i in enumerate(items)}
            with os.scandir(here) as entries:
                for e in entries:
                    if sel.covers(chosen, f"{path}/{e.name}".lstrip("/"), e.is_dir(follow_symlinks=False)):
                        mine = self._local_item(path, e)
                        if e.name in by_name:
                            items[by_name[e.name]] = mine
                        else:
                            items.append(mine)
            items.sort(key=lambda i: (not i["is_dir"], i["name"].casefold(), i["name"]))
        return {"items": items, "stale": found.stale}

    def peek(self, path=""):
        """The last known contents of an iCloud folder, without waiting for iCloud."""
        listing = self.drive.saved(path)
        return listing and {"items": [self._cloud_item(i) for i in listing.items], "stale": False}

    def fetch(self, path, size, modified):
        """A copy of a file that was just listed, for its thumbnail."""
        path = clean(path)
        return {"path": str(self.drive.open_copy(path, Item(path, split(path)[1], False, size, datetime.fromisoformat(modified))))}

    def search(self, text):
        if self.settings["sync_path"] == "":
            text, found = text.casefold(), []
            for folder, folders, files in os.walk(self.settings["local_path"]):
                base = self._cloud_folder(folder)
                with os.scandir(folder) as entries:
                    found += [self._local_item(base, e) for e in entries if text in e.name.casefold()]
            return {"items": sorted(found, key=lambda i: (not i["is_dir"], i["name"].casefold())), "stale": False}
        return {"items": [self._cloud_item(i) for i in self.drive.search(text)], "stale": False}

    def _walk(self):
        root = self.settings["local_path"]
        for folder, _, files in os.walk(root) if root else ():
            base = self._cloud_folder(folder)
            for name in files:
                yield base, folder, name

    def _cloud_folder(self, folder):
        """The iCloud path of a folder on this computer."""
        inner = Path(folder).relative_to(self.settings["local_path"]).parts
        return "/".join([*filter(None, [self.settings["sync_path"]]), *inner])

    def recent(self):
        found = []
        root = self.settings["local_path"]
        for folder, _, _ in os.walk(root) if root else ():
            base = self._cloud_folder(folder)
            with os.scandir(folder) as entries:
                found += [self._local_item(base, e) for e in entries if not e.is_dir(follow_symlinks=False)]
        return {"items": sorted(found, key=lambda i: i["modified"], reverse=True)[:100], "stale": False}

    def conflicts(self):
        return sorted(f"{base}/{name}".lstrip("/") for base, _, name in self._walk() if _CONFLICT.search(name))

    def conflict_items(self):
        found = []
        for path in self.conflicts():
            local = self._local(path)
            with os.scandir(local.parent) as entries:
                found += [self._local_item(split(path)[0], e) for e in entries if e.name == local.name]
        return {"items": found, "stale": False}

    # --- file actions

    def open(self, path):
        path = clean(path)
        local = self._local(path)
        if local:
            if not local.exists():
                raise FileNotFoundError(local.name)
            return {"path": str(local), "read_only": False}
        return {"path": str(self.drive.open_copy(path)), "read_only": True}

    def save_copy(self, path, dest):
        self.drive.save_copy(path, dest)

    def mkdir(self, path):
        path = clean(path)
        local = self._local(path, True)
        if local:
            local.mkdir()
            self.scheduler.changed()
        else:
            self.drive.mkdir(path)

    def upload(self, src, folder):
        src, folder = Path(src), clean(folder)
        local = self._local(folder, True)
        self._not_into_itself(src, local)
        if not local:
            return self.drive.upload(src, folder)
        _free(local / src.name)
        self._transfer(str(src.parent), src.name, str(local), src.name, src.is_dir(), "copy")
        self.scheduler.changed()

    def _not_into_itself(self, src, local):
        """rclone would copy the copies too, over and over, and all of it would go up to iCloud."""
        real = src.resolve()
        if local and local.resolve().is_relative_to(real):
            raise ValueError("A folder can't go inside itself.")
        if self.settings["sync_path"] is not None and Path(self.settings["local_path"]).resolve().is_relative_to(real):
            raise ValueError(f"“{src.name}” has your synced iCloud files in it, so it can't be added to iCloud.")

    def _transfer(self, src_fs, src, dst_fs, dst, is_dir, verb):
        def join(fs, path):
            return fs + ("" if fs.endswith(":") else "/") + path
        if is_dir:
            extra = {"deleteEmptySrcDirs": True} if verb == "move" else {}
            self.rc.call(f"sync/{verb}", {"srcFs": join(src_fs, src), "dstFs": join(dst_fs, dst),
                                          "createEmptySrcDirs": True, **extra})
            if verb == "move" and os.path.isdir(join(src_fs, src)):
                self.rc.call("operations/rmdirs", {"fs": src_fs, "remote": src})
        else:
            self.rc.call(f"operations/{verb}file", {"srcFs": src_fs, "srcRemote": src,
                                                    "dstFs": dst_fs, "dstRemote": dst}, timeout=3600)

    def move(self, src, dst):
        src, dst = clean(src), clean(dst)
        self._protect(src)
        if src == dst:
            return
        if _inside(dst, src):
            raise ValueError("A folder can't be moved into itself.")
        here = self._local(src)
        is_dir = here.is_dir() if here else None
        if here is None and self.settings["selection"] is not None:
            is_dir = self.drive._stat(src).is_dir
        there = self._local(dst, is_dir)
        if not here and not there:
            return self.drive.move(src, dst)
        if there and not (here and there.exists() and here.samefile(there)):
            _free(there)
        if here and there:
            here.rename(there)
        elif here:
            self.drive._require_free(dst)
            self._transfer(str(here.parent), here.name, self.base, dst, here.is_dir(), "move")
        else:
            is_dir = self.drive._stat(src).is_dir
            self._transfer(self.base, src, str(there.parent), there.name, is_dir, "move")
        self.drive._index = None
        self.scheduler.changed()

    def copy(self, src, dst):
        """A copy of a file or folder, wherever each side is: here or only in iCloud."""
        src, dst = clean(src), clean(dst)
        here = self._local(src)
        if here is not None and not os.path.lexists(here):
            raise FileNotFoundError(split(src)[1])
        is_dir = here.is_dir() if here else self.drive._stat(src).is_dir
        if is_dir and _inside(dst, src):
            raise ValueError("A folder can't be copied into itself.")
        there = self._local(dst, is_dir)
        if here and there:
            (shutil.copytree if is_dir else shutil.copy2)(here, there)
        elif here:
            self.drive._require_free(dst)
            self._transfer(str(here.parent), here.name, self.base, dst, is_dir, "copy")
        elif there:
            self._transfer(self.base, src, str(there.parent), there.name, is_dir, "copy")
        else:
            self.drive._require_free(dst)
            self._transfer(self.base, src, self.base, dst, is_dir, "copy")
        self.drive._index = None
        self.scheduler.changed()

    def _taken(self, folder):
        local = self._local(folder, True)
        if local:
            return {n.casefold() for n in os.listdir(local)} if local.is_dir() else set()
        return {raw["Name"].casefold() for raw in self.drive._raw(folder)}

    @staticmethod
    def _free_name(name, taken, is_dir):
        """'o.txt' → 'o copy.txt', then 'o copy 2.txt', as Finder does."""
        stem, dot, ext = (name, "", "") if is_dir or name.startswith(".") or "." not in name else name.rpartition(".")
        for n in range(1, 10000):
            new = f"{stem} copy{'' if n == 1 else f' {n}'}{dot}{ext}"
            if new.casefold() not in taken:
                return new
        raise FileExistsError(name)

    def paste(self, paths, folder, cut):
        """Copy (or move, for cut) each item into folder. A name that's taken gets 'copy' added, so nothing
        is ever replaced. One that fails doesn't stop the rest: {"done": n, "failed": [(name, why)]}."""
        folder, paths = clean(folder), [clean(p) for p in paths]
        if any(p and _inside(folder, p) for p in paths):
            raise ValueError("A folder can't be put inside itself.")
        taken, done, failed = self._taken(folder), 0, []
        for path in paths:
            parent, name = split(path)
            if cut and parent == folder:
                continue        # it's there already
            try:
                if name.casefold() in taken:
                    local = self._local(path)
                    is_dir = local.is_dir() if local and local.exists() else self.drive._stat(path).is_dir
                    name = self._free_name(name, taken, is_dir)
                target = f"{folder}/{name}".lstrip("/")
                (self.move if cut else self.copy)(path, target)
                taken.add(name.casefold())
                done += 1
            except (OSError, ValueError, RcloneError) as e:
                failed.append((split(path)[1], explain(e)))
        return {"done": done, "failed": failed}

    def trash(self, path, is_dir):
        path = clean(path)
        self._protect(path)
        local = self._local(path, is_dir)
        if not local:
            return self.drive.trash(path, is_dir)
        if not os.path.lexists(local):      # only in iCloud: not downloaded yet, or it can't be
            problem = self.syncer._folder_problem()
            if problem:         # an unplugged disk, say: everything would seem to be only in iCloud
                raise ValueError(problem)
            self.drive.trash(path, is_dir)
            inner = self._inner(path)
            self.syncer.retry_skipped([p for p in self.syncer.skipped() if _inside(p, inner)])      # nothing left to report
            return self.scheduler.changed()
        from gi.repository import Gio
        Gio.File.new_for_path(str(local)).trash(None)
        self.scheduler.changed()

    # --- choosing the synced folder

    def _check_folders(self, path, local):
        path, local = clean(path), Path(local).expanduser().resolve()
        data = self.data.resolve()
        if local == Path.home() or local in Path.home().parents or local in data.parents or \
                local == data or data in local.parents:
            raise ValueError("Choose a folder of its own on this computer, such as iCloud in your home folder.")
        if local.exists() and not local.is_dir():
            raise ValueError("That's a file, not a folder.")
        return path, local

    def _chosen(self, path, selection):
        chosen = sel.tidy(selection)
        if chosen is not None and path:
            raise ValueError("Choosing folders works for all of iCloud Drive, not inside one folder.")
        if chosen is not None and not chosen["folders"] and not chosen["files"] and not chosen["loose"]:
            raise ValueError("Choose at least one folder.")
        return chosen

    def preview_sync(self, path, local, selection=None):
        """What setting up would do. selection: only these folders (see selection.py), None for everything."""
        path, local = self._check_folders(path, local)
        chosen = self._chosen(path, selection)
        if path:
            self.drive._stat(path)
        free = self._freeable(local, chosen)[1] if chosen is not None and local.is_dir() else None
        if is_empty(local):     # os.walk of a missing folder is empty too
            self._too_big = None
            return {"empty": True, "fits": True, "free_bytes": self._free_bytes(local), "free": free}
        if chosen is not None and not any(sel.covers(chosen, str(Path(f, n).relative_to(local)), False)
                                          for f, _, names in os.walk(local) for n in names):
            local_side = self._empty()      # nothing chosen is here yet, so there's nothing to compare
        else:
            local_side = local if local.exists() else self._empty()
        p = preview(self.rc, local_side, self.drive._fs(path), sel.rules(chosen))
        room = self._free_bytes(local)
        fits = p.download_bytes + SPARE_BYTES < room
        self._too_big = None if fits else (path, str(local))
        return {"empty": False, "upload": p.only_local, "download": p.only_remote, "differ": p.differ,
                "download_bytes": p.download_bytes, "free_bytes": room, "fits": fits, "free": free}

    def _freeable(self, local, chosen):
        """Files here that won't be kept any more and are safely in iCloud: same size and time.
        ([paths], {"files": n, "bytes": size, "kept": files that aren't in iCloud like this})"""
        left = [str(Path(f, n).relative_to(local)) for f, _, names in os.walk(local) for n in names]
        left = [p for p in left if not sel.covers(chosen, p, False) and not p.endswith(PARTIAL)]
        if not left:
            return [], {"files": 0, "bytes": 0, "kept": 0}
        tops = sorted({p.split("/")[0] for p in left if "/" in p})
        rules = [*(["+ /*"] if any("/" not in p for p in left) else []),
                 *[f"+ /{sel._literal(t)}/**" for t in tops], "- **"]
        there, here = listing(self.rc, self.drive._fs(""), rules), listing(self.rc, local, rules)
        safe = [p for p in left if p in there and p in here and there[p][0] == here[p][0]
                and abs(there[p][1] - here[p][1]) <= 1]
        return safe, {"files": len(safe), "bytes": sum(here[p][0] for p in safe), "kept": len(left) - len(safe)}

    def _free_space(self, local, chosen):
        """Remove local copies of what's no longer kept, checking again that each is in iCloud."""
        safe, _ = self._freeable(local, chosen)
        for p in safe:
            (local / p).unlink(missing_ok=True)
        for folder, _, _ in sorted(os.walk(local), key=lambda w: -len(w[0])):
            inner = str(Path(folder).relative_to(local))
            if inner != "." and not sel.covers(chosen, inner, True) and not sel.partly(chosen, inner):
                try:
                    Path(folder).rmdir()        # only if empty
                except OSError:
                    pass

    _too_big = None

    def _free_bytes(self, folder):
        while not folder.exists():
            folder = folder.parent
        return shutil.disk_usage(folder).free

    def _game_started(self):
        """Stops a running sync when a game starts. It carries on where it left off once the game closes."""
        game = self.playing()
        if game:
            self._game, self._cut_by_game = game, True
            return f"Paused while {game} is running"

    def _disk_problem(self):
        """Stops a download that would fill the disk."""
        if self._free_bytes(Path(self.settings["local_path"])) < SPARE_BYTES:
            return "This computer's disk is almost full, so syncing stopped. Make room, then try again."

    def update_progress(self):
        """Ask how a running sync is doing. True if there's something new to show."""
        before = self._progress
        if not self._syncing:
            self._progress, self._samples = None, []
            return before is not None
        now = time.monotonic()
        try:
            new = self.rc.progress()
        except (RcloneError, KeyError):
            new = None      # rclone isn't answering, which counts as not moving
        if new is None:
            new = {k: v for k, v in (before or {}).items() if k not in ("speed", "still")}
            if not new:
                return False
        moved = (new["bytes_done"], new["done"], new["listed"], new["steps"])
        if not self._samples or moved != self._samples[-1][2]:
            self._samples = [s for s in self._samples if now - s[0] < 20] + [(now, new["bytes_done"], moved)]
        first, last = self._samples[0], self._samples[-1]
        still = now - last[0]
        speed = max(0, last[1] - first[1]) / (now - first[0]) if now > first[0] and still < 15 else 0
        self._progress = {**new, "speed": round(speed), "still": int(still // 30 * 30)}
        return self._progress != before

    def _next_try(self):
        """When the app will next check by itself, as a clock time."""
        if self._syncing or self.settings["paused"] or self.settings["sync_path"] is None:
            return None
        left = self._retry_at - time.monotonic() if self._pending else self.scheduler.seconds_until_next()
        return None if left is None else time.time() + max(0, left)

    def restart_sync(self):
        """For a sync that seems stuck: stop it and carry on from where it was."""
        with self._between_syncs():
            pass
        self.sync_now()

    def _empty(self):
        folder = self.data / "empty"
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def setup_sync(self, path, local, selection=None, free=False):
        """free: also remove local copies of what's no longer kept, when they're safely in iCloud."""
        path, local = self._check_folders(path, local)
        chosen = self._chosen(path, selection)
        if self._too_big == (path, str(local)):
            raise ValueError("There isn't enough free space on this computer for these files.")
        with self._between_syncs():
            local.mkdir(parents=True, exist_ok=True)
            if free and chosen is not None:
                self._free_space(local, chosen)
            # Old records go first: with them, files missing from this folder would count as deletions.
            Syncer(self.rc, local, "", self.machine, self.data / "recovered", self.data / "sync").forget_records()
            (self.data / "sync" / "skipped.json").unlink(missing_ok=True)
            (self.data / "sync" / "running.json").unlink(missing_ok=True)
            self.settings.update(sync_path=path, local_path=str(local), selection=chosen, last_sync=None,
                                 pending="combine", paused=False)
            self.scheduler.resume()
            self._skipped, self._problem, self._pending, self._retry_at = [], None, "combine", 0
        self.changed()

    def stop_syncing(self):
        """Forget the synced folder. Files stay where they are on both sides."""
        with self._between_syncs():
            if self.syncer:
                self.syncer.forget_records()
            self.settings.update(sync_path=None, local_path=None, selection=None, last_sync=None, pending=None)
            self._problem = self._pending = None
        self.changed()

    @contextmanager
    def _between_syncs(self):
        """Stop a running sync (it continues later) and hold the next one back."""
        self._interrupted = True
        try:
            self.rc.stop_sync()
            if not self._work.acquire(timeout=60):
                raise ValueError("Syncing is still stopping. Try again in a minute.")
        finally:
            self._interrupted = False
        try:
            yield
        finally:
            self._work.release()

    # --- syncing

    # --- files that can't sync

    def _inner(self, path):
        """An iCloud path as the synced folder sees it."""
        root = self.settings["sync_path"] or ""
        path = clean(path)
        return path[len(root):].lstrip("/") if _inside(path, root) else None

    def _outer(self, inner):
        return "/".join(filter(None, [self.settings["sync_path"], inner]))

    def skipped_items(self):
        """What can't sync and why, and what you chose to leave out."""
        syncer = self.syncer
        if not syncer:
            return {"items": [], "ignored": []}
        item = lambda p: {"path": self._outer(p), "name": split(p)[1], "folder": self._outer(split(p)[0])}
        details = syncer.skip_details()
        self._details = {**self._details, **details}
        for p in self._skipped:
            if p not in details:        # being tried again right now, so it's off the saved list for a moment
                details[p] = {**self._details.get(p, {"why": "It couldn't be copied.", "at": 0}), "now": True}
        return {"items": [{**item(p), "now": False, **d} for p, d in sorted(details.items())],
                "ignored": [item(p) for p in syncer.ignored_files()]}

    def _files_action(self, paths, act):
        inner = [p for p in map(self._inner, paths) if p]
        with self._between_syncs():
            act(self.syncer, inner)
            ignored = set(self.syncer.ignored_files())
            self._skipped = [p for p in self._skipped if p not in ignored]
        self.scheduler.sync_now()
        self.changed()

    def ignore(self, paths):
        self._files_action(paths, lambda s, inner: s.ignore(inner, also=self._skipped))

    def unignore(self, paths):
        self._files_action(paths, lambda s, inner: s.unignore(inner))

    def retry(self, paths):
        self._asked = True
        self._files_action(paths, lambda s, inner: s.retry_skipped(inner))

    def sync_now(self):
        self._asked = True      # you'll hear when it's done, even if nothing changed
        if self.syncer:
            self.syncer.retry_skipped()
        self._retry_at = self._failures = 0
        self.scheduler.sync_now()

    def pause(self):
        self.settings.update(paused=True)
        self.scheduler.pause()
        self.rc.stop_sync()
        self.changed()

    def resume(self):
        self.settings.update(paused=False)
        self.scheduler.resume()
        self.changed()

    def decide(self, choice):
        """Answer a stopped sync: 'delete' carries out the deletions, 'restore' brings the files back."""
        state = self._problem[0] if self._problem else None
        if (state, choice) not in (("mass_delete", "delete"), ("mass_delete", "restore"), ("needs_resync", "restore")):
            raise ValueError("There's nothing to decide any more.")
        if choice == "delete" and not self._can_delete:
            raise ValueError("One side is completely empty, so the files can only be brought back.")
        self._pending = "delete" if choice == "delete" else "combine"
        if choice != "delete":
            self.settings.update(pending="combine")
        self._problem, self._retry_at = None, 0
        self.settings.update(paused=False)
        self.scheduler.resume()
        self.changed()

    def _sync(self, how=None):
        self._resumed, self._syncing = self.syncer.was_cut_off(), True
        asked, self._asked, self.rc.changes = self._asked, False, (0, 0)
        self.rc.allow_sync()
        self.changed()
        try:
            if how == "combine":
                result = self.syncer.combine()
            else:
                result = self.syncer.run(allow_mass_delete=how == "delete")
        except RcloneError as e:
            result = _Failed(e.kind, e.detail)
        except OSError as e:
            result = _Failed(ErrorKind.OTHER, f"{e.strerror}: {e.filename}")
        finally:
            self._syncing, self._count, self._progress, self._samples = False, (0, 0), None, []
        self._report(result, how)
        if result.ok and not self._interrupted and not self._game:
            self._tell_done(asked)
        self.changed()

    def _tell_done(self, asked):
        copied, deleted = self.rc.changes
        said = [f"{n} file{'' if n == 1 else 's'} {word}" for n, word in ((copied, "copied"), (deleted, "deleted")) if n]
        if said:
            self.notify("synced", "Sync finished", f"{' and '.join(said)}. Everything is up to date.")
        elif asked:
            self.notify("synced", "iCloud Drive is up to date", "Nothing needed to change.")

    def _report(self, result, how):
        if result.conflicts:
            n = len(result.conflicts)
            self.notify("conflicts", "Both versions were kept",
                        f"{n} file{'s' if n > 1 else ''} changed in two places. Compare them when you can.")
        if how == "delete":
            self._pending = None        # permission to delete covers one attempt
        if not result.ok and (self._interrupted or self.settings["paused"] or self._game):
            return
        if result.ok or result.kind in _DECISIONS:
            self._pending = None
            self.settings.update(pending=None)
        if result.ok:
            self._problem, self._recovered, self._failures = None, None, 0
            new = set(result.skipped) - set(self._skipped)
            self._skipped = result.skipped
            if new:
                self.notify("skipped", "Some files couldn't sync", f"{len(new)} file{'s' if len(new) > 1 else ''} "
                            "couldn't be copied. Everything else is up to date.")
            self.settings.update(last_sync=result.finished.isoformat())
            return
        if result.kind is ErrorKind.OFFLINE or (result.kind is ErrorKind.AUTH and not self.online()):
            self._problem = ("offline", "Waiting for a connection.")
        elif result.kind is ErrorKind.AUTH:
            self._suspect = True
        elif result.kind in _DECISIONS:
            state = _DECISIONS[result.kind]
            self._can_delete = "empty current" not in result.detail
            message = ("More than half of the files would be deleted, so syncing stopped."
                       if state == "mass_delete" else "Syncing lost track of changes and needs to compare both sides.")
            self._problem = (state, message)
            self.notify(state, "Syncing needs your decision", message)
        else:
            before = self._problem
            self._problem = ("error", result.detail)
            if not before or before[0] != "error":
                self.notify("error", "Syncing isn't working", result.detail.splitlines()[0][:200])
        if result.kind is not ErrorKind.AUTH:
            self._retry_at = time.monotonic() + min(900, 30 * 2 ** min(self._failures, 5))
            self._failures += 1

    _retry_at, _resumed, _asked, _cut_by_game, _details = 0, False, False, False, {}

    # --- sign-in

    def _auth_error(self):
        if self._signing_in is None and self.online():
            self._suspect = self.rc.blocked = True

    def _recover(self):
        """Try once to pick the session up again before bothering the user."""
        self._suspect = False
        if self._recovered is not None and time.monotonic() - self._recovered < 3600:
            self._auth_failed = self.rc.blocked = True      # it worked briefly and failed again
            self.changed()
            return
        self._recovered = time.monotonic()
        self.rc.blocked = False
        self.rc.on_auth = lambda: None
        try:
            self.rc.forget_session()
            self.rc.call("operations/list", {"fs": self.base, "remote": ""})
            self.scheduler.sync_now()
        except RcloneError as e:
            if e.kind is ErrorKind.AUTH:
                self._auth_failed = self.rc.blocked = True
            else:
                self._problem = ("offline", "Waiting for a connection.") if e.kind is ErrorKind.OFFLINE \
                    else ("error", e.detail)
        finally:
            self.rc.on_auth = self._auth_error
        self.changed()

    def begin_sign_in(self, apple_id=None, password=None):
        with self._between_syncs():
            self._signing_in, self.rc.blocked = time.monotonic(), False
            return self._after(self.sign_in.begin(apple_id, password))

    def answer(self, text):
        with self._work:
            return self._after(self.sign_in.answer(text))

    def cancel_sign_in(self):
        with self._work:
            if self._signing_in is not None:
                self.sign_in.cancel()
                self._signing_in, self.rc.blocked = None, self._auth_failed

    def _after(self, step):
        if step.kind == "done":
            self._auth_failed = self._suspect = self.rc.blocked = False
            self._recovered = None
            self._signing_in = None
            self.settings.update(signed_in=_now().isoformat(), last_reminder=None)
            self.scheduler.sync_now()
            self.changed()
        elif step.kind == "failed":
            self._signing_in, self.rc.blocked = None, self._auth_failed
        return {"kind": step.kind, "message": step.message, "choices": step.choices}

    def unlock(self):
        """Try the keyring again."""
        self.rc.config_pass = self.get_key(False)
        self.changed()
        if self.rc.config_pass is None:
            raise ValueError("The keyring is still locked, or its key is gone.")

    def start_over(self):
        """Without its key the saved sign-in can't be read. Files and sync settings stay."""
        with self._work:
            self.rc.config.unlink(missing_ok=True)
            self.settings.update(signed_in=None, last_reminder=None)
            self.rc.config_pass = self.get_key(True)
        self.changed()

    def _remind(self):
        if not self.settings["signed_in"]:
            return
        last, now = self.settings["last_reminder"], _now()
        if self._auth_failed:
            key = expired_key(now) if last != expired_key(now) else None
        else:
            key = due(datetime.fromisoformat(self.settings["signed_in"]), now, last)
        if not key:
            return
        if key.startswith("expired"):
            title, text = "Your iCloud sign-in has ended", "Sign in again to keep your files in sync."
        else:
            title = "Renew your iCloud sign-in"
            text = f"It ends in {key} day{'s' if key != '1' else ''}. Renewing takes a minute."
        self.settings.update(last_reminder=key)
        self.notify("renew", title, text)

    # --- called about once a second by one worker thread

    def tick(self):
        with self._work:
            if self.rc.config_pass is None:
                return
            if self._signing_in is not None:
                if time.monotonic() - self._signing_in > SIGN_IN_LIMIT:
                    self.cancel_sign_in()
                return
            if self._suspect:
                self._recover()
            self._remind()
            if self._auth_failed or self.rc.blocked or not self.settings["signed_in"] or self.settings["sync_path"] is None:
                return
            if self.settings["paused"]:
                return
            game = self.playing()
            if game != self._game:
                if not game and self._cut_by_game:
                    self._cut_by_game = False
                    self.scheduler.sync_now()       # finish what the game interrupted
                self._game = game
                self.changed()
            if game:
                return      # nothing syncs while you play; what's due runs when the game closes
            if self._pending:
                if time.monotonic() >= self._retry_at:
                    self._sync(self._pending)
            elif not (self._problem and self._problem[0] in ("mass_delete", "needs_resync")):
                self.scheduler.tick()

class _Failed:
    ok, conflicts = False, ()

    def __init__(self, kind, detail):
        self.kind, self.detail = kind, detail
