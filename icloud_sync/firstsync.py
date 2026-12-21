"""Make the first sync safe. rclone's own first sync lets one side's version replace the other's."""
import filecmp, os, tempfile, unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath

@dataclass(frozen=True)
class Preview:
    only_local: list
    only_remote: list
    differ: list
    download_bytes: int = 0
    here: dict = field(default_factory=dict, repr=False)     # {path: (size, modified)}
    there: dict = field(default_factory=dict, repr=False)

def _key(path):
    return unicodedata.normalize("NFC", path).casefold()

def conflict_name(path, machine, taken):
    """'d.txt' becomes 'd (conflict from laptop).txt', numbered if that name is in use."""
    p = PurePosixPath(path)
    used = {_key(t) for t in taken}
    n = 1
    while True:
        label = f" (conflict from {machine}{'' if n == 1 else f' {n}'})"
        name = str(p.with_name(p.stem + label + p.suffix))
        if _key(name) not in used:
            return name
        n += 1

def listing(rc, fs, rules=None):
    """{path: (size, modified)} of every file, or of those the filter rules let through."""
    raw = rc.call("operations/list", {"fs": str(fs), "remote": "", "opt": {"recurse": True, "filesOnly": True},
                                      **({"_filter": {"FilterRule": rules}} if rules else {})}, timeout=3600)
    return {r["Path"]: (r["Size"], datetime.fromisoformat(r["ModTime"]).timestamp())
            for r in raw.get("list") or []}

def is_empty(folder):
    """No files at all, so everything can simply be downloaded and there is nothing to compare."""
    return not any(files for _, _, files in os.walk(folder))

def preview(rc, local, remote, rules=None):
    here, there = listing(rc, local, rules), listing(rc, remote, rules)
    by_key = {_key(p): p for p in there}
    only_local, differ, matched = [], [], set()
    for path, (size, modified) in here.items():
        other = by_key.get(_key(path))
        if other is None:
            only_local.append(path)
            continue
        matched.add(other)
        other_size, other_modified = there[other]
        if size != other_size or abs(modified - other_modified) > 1:
            differ.append(path)
    only_remote = sorted(set(there) - matched)
    return Preview(sorted(only_local), only_remote, sorted(differ), sum(max(0, there[p][0]) for p in only_remote), here, there)

def _same_content(rc, local, remote, path):
    with tempfile.TemporaryDirectory(dir="/var/tmp") as tmp:
        rc.call("operations/copyfile", {"srcFs": remote, "srcRemote": path, "dstFs": tmp, "dstRemote": "f"},
                timeout=3600)
        return filecmp.cmp(Path(local) / path, Path(tmp) / "f", shallow=False)

def prepare(rc, local, remote, p, machine):
    """Set aside this machine's version of every file that differs. Returns the new names."""
    if not p.differ:
        return []
    here, there = p.here, p.there       # listing a large iCloud Drive again would take a minute
    taken, renamed = set(here) | set(there), []
    for path in p.differ:
        if path in there and path in here and here[path][0] == there[path][0] \
                and _same_content(rc, local, remote, path):
            continue
        name = conflict_name(path, machine, taken)
        (Path(local) / path).rename(Path(local) / name)
        taken.add(name)
        renamed.append(name)
    return renamed
