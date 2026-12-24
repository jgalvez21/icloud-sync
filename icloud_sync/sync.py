"""Keep one local folder and one iCloud folder the same."""
import json, os, re, shutil, stat, threading, time, unicodedata, uuid
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from .errors import ErrorKind, RcloneError, classify, scrub
from .firstsync import conflict_name, is_empty, listing, prepare, preview
from .safely import flush, save

RECOVERY_DAYS = 30
RETRY_SKIPPED = 3600
RETRY_DROPPED = 300          # sooner when it was only the connection
PARTIAL = ".icsync-part"     # the ending of a file that is still downloading

def boot_id():
    """Different each time the computer starts."""
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()

@dataclass(frozen=True)
class SyncResult:
    ok: bool
    kind: ErrorKind | None = None
    conflicts: list = field(default_factory=list)
    finished: datetime = field(default_factory=lambda: datetime.now().astimezone())
    detail: str = ""
    skipped: list = field(default_factory=list)

_BAD_FILE = re.compile(r"ERROR : (?!Bisync )(.+?): ((?:Failed to copy|corrupted on transfer|error reading source|failed to open source).*)$",
                       re.I | re.M)
_WHY = [(re.compile(r"sizes? differ", re.I), "iCloud sends a different size than it lists. This happens with some "
                                             "GarageBand, Pages and Keynote files."),
        (re.compile(r"hash(es)? differ|corrupted", re.I), "The copy didn't match the original."),
        (re.compile(r"permission denied", re.I), "This computer won't let the app read or write it."),
        (re.compile(r"name too long", re.I), "Its name is too long for this computer."),
        (re.compile(r"no space left", re.I), "The disk is full.")]

DROPPED = "The connection to iCloud dropped while copying it."
_REQUEST = re.compile(r'[A-Z][a-z]+ "https?://[^"\s]*(?:": )?')       # how Go starts an error about a request, before its cause
_CUT_OFF = re.compile(r"\bEOF\b|http2: |stream error|broken pipe|connection (?:lost|closed)|closed (?:idle|network) connection|time(?:d )?out", re.I)

def _why(message):
    """A plain reason for rclone's error about one file. Never its links: they carry access tokens."""
    request = _REQUEST.search(message)
    cause = message[request.end():] if request else message.split(": ", 1)[-1]
    for pattern, text in _WHY:
        if pattern.search(_REQUEST.sub("", message)):
            return text
    if not cause or _CUT_OFF.search(cause) or classify(cause) is ErrorKind.OFFLINE:
        return DROPPED
    return scrub(cause)[:160]

def _saved_why(why):
    """Older versions saved the start of the link without the cause, or the cause in rclone's words."""
    return DROPPED if why and (_REQUEST.match(why) or why.startswith("http2: ")) else why or "It couldn't be copied."

_PART_NAME = re.compile(rf"\.[0-9a-f]{{8}}{re.escape(PARTIAL)}$")

def _bad_files(log):
    """The files rclone couldn't copy. A bad download is reported under its temporary name."""
    return set(_bad_reasons(log))

def _bad_reasons(log):
    """{file: why} for the files rclone couldn't copy."""
    return {_PART_NAME.sub("", name): _why(message) for name, message in _BAD_FILE.findall(log)}

def _missing_files(log):
    """The files rclone listed but didn't find when it came to copy them."""
    return {name for name, message in _BAD_FILE.findall(log)
            if re.search(r"failed to open source.*no such file or directory", message, re.I)}

_OUT_OF_SYNC = re.compile(r"not (?:found|equal) in .* - (.+)$", re.M)

def _literal(path):
    """A filter rule matching exactly this path."""
    return "/" + re.sub(r"([\\*?\[\]{}])", r"\\\1", path)

def _key(path):
    """iCloud treats names as equal when only case or accent encoding differs."""
    return unicodedata.normalize("NFC", path).casefold()

def _join(fs, path):
    return fs + ("" if fs.endswith(":") else "/") + path

class Syncer:
    def __init__(self, rc, local, remote, machine, recovery, state_dir, rules=None):
        """rules: rclone filter rules when only part of iCloud Drive is kept here (see selection.py)."""
        self.rc, self.local, self.remote, self.rules = rc, Path(local), remote, rules
        self.machine, self.recovery, self.state_dir = machine, Path(recovery), Path(state_dir)
        self._marker, self._work = self.state_dir / "folder.json", self.state_dir / "bisync"
        self._skip_file, self._good = self.state_dir / "skipped.json", self.state_dir / "good"
        self._ignore_file = self.state_dir / "ignored.json"     # files you chose to leave out for good
        self._running = self.state_dir / "running.json"     # there from the start of a sync until one succeeds

    # --- the folder itself

    def _state(self):
        try:
            return json.loads(self._marker.read_text())
        except (OSError, ValueError):
            return None

    def _folder_problem(self):
        """An unmounted disk leaves an empty folder behind. That must not look like 'everything was deleted'."""
        state = self._state()
        if not self.local.is_dir():
            return "The synced folder is missing. Reconnect its disk or put the folder back."
        if not state or state["path"] != str(self.local) or state["inode"] != self.local.stat().st_ino:
            return "The synced folder isn't the one that was set up. Reconnect its disk or set up syncing again."
        return None

    def _mark_folder(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        old = self._state() or {}
        save(self._marker, json.dumps({"path": str(self.local), "inode": self.local.stat().st_ino,
                                       "id": old.get("id") or uuid.uuid4().hex[:8]}))

    # --- carrying on after being cut off

    def was_cut_off(self):
        return self._running.exists()

    def _power_was_lost(self):
        """The computer has restarted since a sync that never finished."""
        try:
            return json.loads(self._running.read_text())["boot"] != boot_id()
        except FileNotFoundError:
            return False
        except (ValueError, KeyError, TypeError):
            return True

    def _begin(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        save(self._running, json.dumps({"boot": boot_id()}))

    def _repair(self, there):
        """A power cut can leave a finished download with its right date but part of its data missing. Fetch
        those again, or they'd look like edits. Only a file that matches the beginning of iCloud's version counts
        as damaged; anything else is somebody's work and is left alone. there: iCloud's files."""
        names, repaired = {_key(p): p for p in there}, []
        for folder, _, files in os.walk(self.local):
            for name in files:
                file = Path(folder, name)
                path = file.relative_to(self.local).as_posix()
                info, remote = os.lstat(file), names.get(_key(path))
                if remote is None or not stat.S_ISREG(info.st_mode):
                    continue
                size, modified = there[remote]
                if info.st_size < size and abs(info.st_mtime - modified) <= 1:
                    whole = Path(folder, f"{uuid.uuid4().hex}{PARTIAL}")
                    try:
                        self.rc.call("operations/copyfile", {
                            "srcFs": self.remote, "srcRemote": remote, "dstFs": str(self.local),
                            "dstRemote": whole.relative_to(self.local).as_posix(),
                            "_config": {"PartialSuffix": PARTIAL}}, timeout=3600)
                        if self._begins_with(whole, file):
                            whole.replace(file)
                            repaired.append(path)
                    finally:
                        whole.unlink(missing_ok=True)
        return repaired

    @staticmethod
    def _begins_with(whole, start):
        with open(whole, "rb") as a, open(start, "rb") as b:
            while piece := b.read(1 << 20):
                if a.read(len(piece)) != piece:
                    return False
        return True

    # --- files that can't be copied

    def _skips(self):
        try:
            saved = json.loads(self._skip_file.read_text())
            return {p: s for p, s in saved.items() if not p.endswith(PARTIAL)}     # older versions saved those
        except (OSError, ValueError):
            return {}

    def _save_skips(self, skips):
        save(self._skip_file, json.dumps(skips))

    def skipped(self):
        """Files iCloud or the disk wouldn't hand over. They're left alone on both sides."""
        return sorted(self._skips())

    def skip_details(self):
        """{file: {"why": reason, "at": when it last failed}}"""
        return {p: {"why": _saved_why(s.get("why")), "at": s.get("at") or 0} for p, s in self._skips().items()}

    def ignored_files(self):
        try:
            return sorted(json.loads(self._ignore_file.read_text()))
        except (OSError, ValueError):
            return []

    def ignore(self, paths, also=()):
        """Stop trying these: they're left out of syncing for good, and no longer reported.
        Only files that can't sync now, so they're left out already and nothing looks deleted.
        also: files the last sync couldn't copy that are off the list while they're tried again."""
        skips = self._skips()
        chosen = [p for p in paths if p in skips or p in also]
        self.state_dir.mkdir(parents=True, exist_ok=True)
        save(self._ignore_file, json.dumps(sorted(set(self.ignored_files()) | set(chosen))))
        self._save_skips({p: s for p, s in skips.items() if p not in chosen})

    def unignore(self, paths):
        """Sync these again. If they differ on each side, both versions are kept."""
        save(self._ignore_file, json.dumps([p for p in self.ignored_files() if p not in paths]))

    def retry_skipped(self, paths=None):
        """Try these again at the next sync, or all of them."""
        skips = self._skips()
        if skips:
            self._save_skips({p: {**s, "at": 0} if paths is None or p in paths else s for p, s in skips.items()})

    def _seen(self, path):
        try:
            info = os.lstat(self.local / path)
            return [info.st_size, info.st_mtime_ns]
        except OSError:
            return None

    def _expire_skips(self, backup):
        """Try skipped files again after a while, or once they change. Returns older versions set aside:
        their newer iCloud version should replace them, not look like a conflict."""
        skips, aside = self._skips(), set()
        for path, skip in list(skips.items()):
            same = self._seen(path) == skip["seen"]
            wait = RETRY_DROPPED if _saved_why(skip.get("why")) == DROPPED else RETRY_SKIPPED
            if same and time.time() - skip["at"] < wait:
                continue
            del skips[path]
            if same and skip["old"]:
                self._move(self.local / path, backup / path)
                aside.add(path)
        if self._skip_file.exists():
            self._save_skips(skips)
        return aside

    @staticmethod
    def _move(source, target):
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(source, target)

    def _put_back(self, backup, paths):
        """rclone sets the old version aside before downloading the new one. If that failed, return it."""
        back = set()
        for path in paths:
            if os.path.lexists(backup / path) and not os.path.lexists(self.local / path):
                self._move(backup / path, self.local / path)
                back.add(path)
        return back

    @staticmethod
    def _files_in(folder):
        return {Path(at, name).relative_to(folder).as_posix() for at, _, names in os.walk(folder) for name in names}

    # --- rclone's record of the last good sync

    def forget_records(self):
        """After this, nothing can be taken for a deletion until both sides have been combined again."""
        for folder in (self.state_dir / "good.new", self._good, self._work):
            shutil.rmtree(folder, ignore_errors=True)

    def _keep_record(self):
        # The files must be safely on disk first. A record of files that a power cut then empties would
        # make them look edited here, and the empty versions would replace the good ones in iCloud.
        flush(self.local)
        part, fresh = self.state_dir / "good.part", self.state_dir / "good.new"
        for folder in (part, fresh):
            shutil.rmtree(folder, ignore_errors=True)
        part.mkdir()
        for file in self._work.glob("*.lst"):
            shutil.copy2(file, part)
        flush(self.state_dir)
        part.rename(fresh)      # from here on good.new is complete
        shutil.rmtree(self._good, ignore_errors=True)
        fresh.rename(self._good)

    def _restore_record(self):
        """A copy that fails midway makes rclone discard its record of the last good sync. Working from
        that record again is safe: whatever was already copied is simply found to be the same."""
        fresh = self.state_dir / "good.new"
        if fresh.exists():      # cut off while replacing the older record
            shutil.rmtree(self._good, ignore_errors=True)
            fresh.rename(self._good)
        good = list(self._good.glob("*.lst"))
        if len(good) == 2:
            self._work.mkdir(parents=True, exist_ok=True)
            for file in good:
                shutil.copy2(file, self._work)

    def _recorded(self):
        """{path: is it a folder} from the last good sync."""
        found = {}
        for record in self._good.glob("*.path1.lst"):
            for line in record.read_text(errors="replace").splitlines():
                match = re.match(r'^([-d]) .*? ("(?:[^"\\]|\\.)*")$', line)
                if match:
                    try:
                        found[json.loads(match[2])] = match[1] == "d"
                    except ValueError:
                        pass
        return found

    # --- running

    def _bisync(self, force=False, resync=False, max_delete=50):
        self.rc.call("fscache/clear", {})
        backup = self.recovery / f"{datetime.now():%Y-%m-%d %H.%M.%S.%f}"
        aside, tried_again, dropped, deleted = self._expire_skips(backup), False, set(), set()
        params = {
            "path1": str(self.local), "path2": self.remote, "workdir": str(self._work),
            "resilient": True, "recover": True, "createEmptySrcDirs": True, "maxLock": "15m",
            "conflictResolve": "none", "conflictLoser": "num", "maxDelete": max_delete,
            "conflictSuffix": f"ics-{self._state()['id']}-mine,ics-{self._state()['id']}-icloud",
            "backupDir1": str(backup), "_config": {"PartialSuffix": PARTIAL}}
        if resync:
            # 'newer' matters: a file edited in iCloud while this runs must not be replaced by the older copy.
            params.update(resync=True, resyncMode="newer")
        try:
            for _ in range(50):
                problem = self._folder_problem()
                if problem:
                    raise RcloneError(ErrorKind.OTHER, problem)
                for lock in self._work.glob("*.lck"):
                    lock.unlink()       # only this service syncs here, so a lock is left over from a crash
                skipped = self._skips()
                left_out = [*skipped, *self.ignored_files()]
                # rclone applies the exclusions first, then the selection's rules
                chosen = {"FilterRule": self.rules} if self.rules else {}
                extra = {"_filter": {**({"ExcludeRule": [_literal(p) for p in left_out]} if left_out else {}), **chosen}}
                extra = extra if extra["_filter"] else {}
                force_now, force = force, False     # each permission covers one attempt
                try:
                    self.rc.call("sync/bisync", {**params, **extra, "force": force_now})
                    self._keep_record()
                    return
                except RcloneError as e:
                    self.forget_records() if resync else self._restore_record()
                    if "context canceled" in e.raw:
                        raise RcloneError(ErrorKind.OTHER, "Syncing was stopped.") from None
                    if "are out of sync" in e.raw and not resync and not tried_again:
                        self._accept_case_renames(backup, set(_OUT_OF_SYNC.findall(e.raw)))
                        tried_again = True
                        continue
                    if "all files were changed" in e.raw and not force_now:
                        # Editing the only file in a folder also trips this guard. rclone checks for mass
                        # deletion first, so the deletions were within the limit when it looked.
                        if 2 * self._count_files() < sum(not d for d in self._recorded().values()):
                            raise RcloneError(ErrorKind.MASS_DELETE, "too many deletes") from None
                        force = True
                        continue
                    reasons = _bad_reasons(e.raw)
                    bad = set(reasons) - set(skipped)
                    if not bad or e.kind in (ErrorKind.OFFLINE, ErrorKind.AUTH, ErrorKind.MASS_DELETE):
                        raise
                    # Deleted here since the sync listed it. Leaving it out would lose its record, and iCloud's copy
                    # would later come back as if it were new. The next try sees the deletion.
                    gone = {p for p in _missing_files(e.raw) & bad if not os.path.lexists(self.local / p)} - deleted
                    deleted |= gone
                    bad -= gone
                    old = self._put_back(backup, bad)
                    again = {p for p in bad if reasons[p] == DROPPED} - dropped - aside      # an old version put back would look like a conflict
                    dropped |= again
                    bad -= again        # these get a second try right away
                    self._save_skips({**skipped, **{p: {"at": time.time(), "seen": self._seen(p), "old": p in old,
                                                        "why": reasons[p]} for p in bad}})
                    error = e
            raise error
        except RcloneError:
            # Files cut off mid-download were set aside too. A real deletion that comes back here is
            # still a deletion in the record, so the next sync simply repeats it.
            self._put_back(backup, aside | self._files_in(backup))
            raise

    def _drop_partials(self):
        """Half-downloaded files left by a crash or power cut must not be uploaded as if they were real."""
        for folder, _, files in os.walk(self.local):
            for name in files:
                if name.endswith(PARTIAL):
                    Path(folder, name).unlink()

    def _count_files(self):
        return sum(len(files) for _, _, files in os.walk(self.local))

    def combine(self):
        """Bring both sides together without deleting. Repeats if files changed while it ran."""
        if not self.local.is_dir():
            return SyncResult(False, ErrorKind.OTHER, detail="The synced folder is missing. Put it back or set up syncing again.")
        self._mark_folder()
        self._drop_partials()
        labelled = self._separate_twins()
        self.forget_records()       # first, so failing at any later point can't leave records that imply deletions
        for _ in range(4):
            try:
                if not is_empty(self.local):
                    found = preview(self.rc, self.local, self.remote, self.rules)
                    repaired = set(self._repair(found.there)) if found.differ else set()
                    found = replace(found, differ=[p for p in found.differ if p not in repaired])
                    labelled += prepare(self.rc, self.local, self.remote, found, self.machine)
                self._begin()
            except RcloneError as e:
                return SyncResult(False, e.kind, labelled, detail=e.detail)
            result = self.resync()
            if result.ok or result.kind is not ErrorKind.NEEDS_RESYNC:
                break
        return SyncResult(result.ok, result.kind, labelled + result.conflicts, detail=result.detail, skipped=result.skipped)

    def resync(self):
        """One pass of combine()."""
        if not self.local.is_dir():
            return SyncResult(False, ErrorKind.OTHER, detail="The synced folder is missing.")
        self._mark_folder()
        self.forget_records()
        return self._attempt(lambda: self._bisync(resync=True), [])

    def run(self, allow_mass_delete=False):
        problem = self._folder_problem()
        if problem:
            return SyncResult(False, ErrorKind.OTHER, detail=problem)
        self._drop_partials()
        labelled = self._separate_twins()
        self._restore_record()      # rclone's own copy may have been cut off halfway
        def sync():
            if self._power_was_lost():
                self._repair(listing(self.rc, self.remote, self.rules))
            self._begin()
            self._follow_case_renames()
            self._bisync(force=allow_mass_delete)
        return self._attempt(sync, labelled)

    def _attempt(self, sync, conflicts):
        try:
            sync()
            more, renamed = self._tidy_conflicts()
            conflicts = conflicts + more
            if renamed:
                self._bisync(max_delete=min(100, 51 + 100 * renamed // (self._count_files() or 1)))
        except RcloneError as e:
            return SyncResult(False, e.kind, conflicts, detail=e.detail)
        self._running.unlink(missing_ok=True)
        self._clean_recovery()
        return SyncResult(True, conflicts=conflicts, skipped=self.skipped())

    # --- names

    def _separate_twins(self):
        """Linux allows both 'a.txt' and 'A.txt'; iCloud would let one replace the other. Relabel the newcomer."""
        labelled, known = [], None
        for folder, folders, files in os.walk(self.local):
            groups = {}
            for name in folders + files:
                groups.setdefault(_key(name), []).append(name)
            if len(groups) == len(folders) + len(files):
                continue
            known = self._recorded() if known is None else known
            base, taken = Path(folder).relative_to(self.local), set(folders + files)
            for names in groups.values():
                names.sort(key=lambda n: ((base / n).as_posix() not in known, os.lstat(Path(folder, n)).st_ctime_ns))
                for name in names[1:]:
                    new = conflict_name(name, self.machine, taken)
                    Path(folder, name).rename(Path(folder, new))
                    taken.add(new)
                    labelled.append((base / new).as_posix())
                    if name in folders:
                        folders[folders.index(name)] = new
        return labelled

    def _accept_case_renames(self, backup, named):
        """Another machine renamed 'b.txt' to 'B.txt'. rclone fetches B.txt but leaves b.txt, which would be a
        duplicate. Set the old one aside if it hasn't been edited here. named: the paths rclone complained about."""
        groups, names = {}, {}
        for folder, _, files in os.walk(self.local):
            base = Path(folder).relative_to(self.local)
            for name in files:
                path = (base / name).as_posix()
                groups.setdefault(_key(path), []).append(path)

        def in_icloud(path):
            """The path as iCloud spells it now."""
            spelled = ""
            for part in path.split("/"):
                if spelled not in names:
                    listing = self.rc.call("operations/list", {"fs": self.remote, "remote": spelled, "opt": {}})
                    names[spelled] = {_key(i["Name"]): i["Name"] for i in listing.get("list") or []}
                name = names[spelled].get(_key(part))
                if name is None:
                    return None
                spelled = f"{spelled}/{name}".lstrip("/")
            return spelled
        known = None
        for paths in groups.values():
            if len(paths) < 2 and paths[0] not in named:
                continue
            known = self._recorded() if known is None else known
            now = in_icloud(paths[0])
            if len(paths) == 1:
                if now and now != paths[0] and paths[0] in known and now not in known:
                    self._move(self.local / paths[0], self.local / now)
                    self._drop_empty((self.local / paths[0]).parent)
                continue
            for old in paths:
                if now in paths and old != now and old in known and now not in known \
                        and (self.local / old).read_bytes() == (self.local / now).read_bytes():
                    self._move(self.local / old, backup / old)
                    self._drop_empty((self.local / old).parent)

    def _drop_empty(self, folder):
        while folder != self.local and not any(folder.iterdir()):
            folder.rmdir()
            folder = folder.parent

    def _follow_case_renames(self):
        """Repeat a rename like 'b.txt' to 'B.txt' in iCloud first. Copying B and deleting b would hit one file."""
        here = {}
        for folder, folders, files in os.walk(self.local):
            base = Path(folder).relative_to(self.local)
            for name in folders + files:
                path = (base / name).as_posix()
                here[_key(path)] = path
        moved = {}
        for old, is_dir in sorted(self._recorded().items(), key=lambda i: i[0].count("/")):
            new = here.get(_key(old))
            if new is None or unicodedata.normalize("NFC", new) == unicodedata.normalize("NFC", old):
                continue
            parent, _, name = old.rpartition("/")
            now = f"{moved.get(parent, parent)}/{name}".lstrip("/")
            if is_dir:
                moved[old] = new
            if now == new or now.rpartition("/")[0] != new.rpartition("/")[0]:
                continue
            step = f"{new}.renaming-{uuid.uuid4().hex[:6]}"
            try:
                self._remote_rename(now, step, is_dir)
            except RcloneError as e:
                if e.kind in (ErrorKind.OFFLINE, ErrorKind.AUTH):
                    raise
                continue        # already renamed or deleted there
            try:
                self._remote_rename(step, new, is_dir)
            except RcloneError:
                self._remote_rename(step, now, is_dir)
                raise

    def _remote_rename(self, source, target, is_dir):
        if is_dir:
            self.rc.call("sync/move", {"srcFs": _join(self.remote, source), "dstFs": _join(self.remote, target),
                                       "createEmptySrcDirs": True, "deleteEmptySrcDirs": True})
        else:
            self.rc.call("operations/movefile", {"srcFs": self.remote, "srcRemote": source,
                                                 "dstFs": self.remote, "dstRemote": target})

    def _tidy_conflicts(self):
        """rclone names the two versions 'a.docx.ics-…1'. Restore iCloud's name and label this machine's copy."""
        pattern = re.compile(rf"^(.*)\.ics-{self._state()['id']}-(mine|icloud)\d+$", re.S)
        found, taken = [], set()
        for folder, _, files in os.walk(self.local):
            for name in files:
                path = Path(folder, name).relative_to(self.local).as_posix()
                taken.add(path)
                match = pattern.match(path)
                if match:
                    found.append((match[2] == "mine", path, match[1]))
        labelled = []
        for mine, path, original in sorted(found):
            target = original
            if mine or original in taken:
                target = conflict_name(original, self.machine, taken)
                labelled.append(target)
            (self.local / path).rename(self.local / target)
            taken.discard(path)
            taken.add(target)
        return labelled, len(found)

    def _clean_recovery(self):
        if not self.recovery.is_dir():
            return
        for folder in self.recovery.iterdir():
            if folder.is_dir() and time.time() - folder.stat().st_mtime > RECOVERY_DAYS * 86400:
                shutil.rmtree(folder, ignore_errors=True)

class Scheduler:
    """Decides when to sync. The service calls tick() about once a second from one worker thread."""
    longest_wait = 60

    def __init__(self, run, interval=300, settle=5, clock=time.monotonic):
        self._run, self.interval, self.settle, self._clock = run, interval, settle, clock
        self._lock = threading.Lock()
        self._first_change = self._last_change = None
        self._ended, self._took, self._now, self.paused = None, 0, True, False

    def changed(self):
        with self._lock:
            self._last_change = self._clock()
            if self._first_change is None:
                self._first_change = self._last_change

    def sync_now(self):
        with self._lock:
            self._now = True

    def pause(self):
        self.paused = True

    def resume(self):
        with self._lock:
            self.paused, self._now = False, True

    def _gap(self):
        """Half an hour at most, or one unusually slow sync would put the next off for hours."""
        return max(self.interval, min(1800, 15 * self._took))

    def seconds_until_next(self):
        """Until the regular check, or None if that isn't known."""
        if self.paused or self._ended is None:
            return None
        return max(0, self._gap() - (self._clock() - self._ended))

    def _due(self, now):
        """Every sync lists all of iCloud Drive, a request per folder. The gaps grow with the time that takes,
        so a large drive doesn't keep Apple's servers busy and get slowed down."""
        if self._now:
            return True
        rested = now - self._ended
        if rested >= self._gap():
            return True
        settled = self._first_change is not None and (
            now - self._last_change >= self.settle or now - self._first_change >= self.longest_wait)
        return settled and rested >= min(300, 2 * self._took)

    def tick(self):
        with self._lock:
            start = self._clock()
            if self.paused or not self._due(start):
                return False
            self._now, self._first_change = False, None
        try:
            self._run()
        finally:
            self._ended = self._clock()
            self._took = self._ended - start
        return True
