"""Which parts of iCloud Drive are kept on this computer, when not all of it is.

A selection is None (everything in the synced folder) or {"folders": [...], "files": bool, "loose": [...]}: the
folders kept, each with everything inside; whether the loose files at the top of iCloud Drive are kept; and folders
whose own loose files are kept though not all their subfolders are. Paths are iCloud paths.
"""
import re


def tidy(selection):
    """Drop folders inside other chosen folders, so each is listed once. None stays None."""
    if selection is None:
        return None
    folders = sorted({f.strip("/") for f in selection.get("folders") or [] if f.strip("/")}, key=str.casefold)
    kept = [f for f in folders if not any(f.startswith(o + "/") for o in folders if o != f)]
    whole = lambda p: any(p == f or p.startswith(f + "/") for f in kept)
    loose = sorted({f.strip("/") for f in selection.get("loose") or [] if f.strip("/") and not whole(f.strip("/"))},
                   key=str.casefold)
    return {"folders": kept, "files": bool(selection.get("files")), "loose": loose}


def _literal(path):
    return re.sub(r"([\\*?\[\]{}])", r"\\\1", path)


def rules(selection):
    """rclone filter rules that let through only what's chosen. None when everything is."""
    if selection is None:
        return None
    selection = tidy(selection)
    return [*(["+ /*"] if selection["files"] else []), *[f"+ /{_literal(f)}/*" for f in selection["loose"]],
            *[f"+ /{_literal(f)}/**" for f in selection["folders"]], "- **"]


def covers(selection, path, is_dir):
    """Is this item kept on this computer?"""
    if selection is None:
        return True
    path = path.strip("/")
    if not path:
        return False
    if any(path == f or path.startswith(f + "/") for f in selection["folders"]):
        return True
    if is_dir:
        return False
    parent = path.rpartition("/")[0]
    return selection["files"] if not parent else parent in selection.get("loose", ())


def partly(selection, path):
    """A folder that isn't kept itself but holds something that is: iCloud Drive itself, or a parent of a chosen folder."""
    if selection is None:
        return False
    path = path.strip("/")
    if not path:
        return True
    return path in selection.get("loose", ()) or any(f.startswith(path + "/") for f in
                                                     [*selection["folders"], *selection.get("loose", ())])


def describe(selection):
    """'3 folders and the files at the top' and the like."""
    if selection is None:
        return "Everything"
    n, files = len(selection["folders"]), selection["files"]
    folders = f"{n} folder{'' if n == 1 else 's'}" if n else ""
    return " and ".join(filter(None, [folders, "the files at the top" if files else ""])) or "Nothing"
