"""When to remind about the 30-day iCloud sign-in."""
import time
from datetime import datetime, timedelta

LIFETIME = timedelta(days=30)
_ORDER = {"7": 1, "3": 2, "1": 3}

def days_left(signed_in, now):
    return max(0, min(30, 30 - (now - signed_in) // timedelta(days=1)))

def expired_key(now):
    return f"expired-{now.astimezone():%Y-%m-%d}"

def due(signed_in, now, last_sent):
    """The reminder to send now, or None. last_sent is the last value this returned."""
    left = 30 - (now - signed_in) // timedelta(days=1)
    key = expired_key(now) if left <= 0 else "1" if left <= 1 else "3" if left <= 3 else "7" if left <= 7 else None
    if key is None or key == last_sent:
        return None
    if last_sent and last_sent.startswith("expired-"):
        return key if key > last_sent and key.startswith("expired-") else None
    return key if _ORDER.get(key, 4) > _ORDER.get(last_sent, 0) else None

def fraction(status):
    """How much of a running sync is done, from 0 to 1. None while it's still looking for changes."""
    p = status.get("progress")
    if not p or not p["files"]:
        return None
    return min(1, p["bytes_done"] / p["bytes"] if p["bytes"] else p["done"] / p["files"])

def _size(n):
    for unit, digits in (("KB", 0), ("MB", 0), ("GB", 1)):
        n /= 1000
        if n < 999.5 or unit == "GB":
            return f"{n:.{digits}f} {unit}"

def progress_text(status):
    """(headline, details) for a running sync."""
    p = status.get("progress")
    if fraction(status) is None:
        return "Picking up where it left off" if status.get("resumed") else "Checking iCloud", f"{p['listed']:,} items so far" if p and p["listed"] else ""
    detail, left = f"{_size(p['bytes_done'])} of {_size(p['bytes'])}", p["seconds_left"]
    if left and left > 60:
        detail += f", about {round(left / 60)} min left" if left < 5400 else f", about {round(left / 3600)} hours left"
    return f"Syncing {p['done']:,} of {p['files']:,} file{'' if p['files'] == 1 else 's'}", detail

def copying(status):
    """'Copying a.jpg and 2 more', or '' when no file is on its way."""
    names = [n.rsplit("/", 1)[-1] for n in ((status.get("progress") or {}).get("current") or [])]
    if status["state"] != "syncing" or not names:
        return ""
    return f"Copying {names[0]}" + (f" and {len(names) - 1} more" if len(names) > 1 else "")

STUCK_SECONDS = 120

def _soon(status):
    left = status.get("next_try") and status["next_try"] - time.time()
    if left is None:
        return ""
    return "in a moment" if left < 45 else f"in about {max(1, round(left / 60))} min"

def activity(status):
    """(what's happening now, a button for it, what the button does). Empty when all is quiet."""
    state, p = status["state"], status.get("progress") or {}
    if state == "syncing":
        if p.get("still", 0) >= STUCK_SECONDS:
            return f"Stuck: nothing has moved for {p['still'] // 60} min", "Restart", "restart_sync"
        if fraction(status) is None:
            return "Finding what's left to do" if status.get("resumed") else "Looking for changes", "Pause", "pause"
        if p.get("speed"):
            return f"{p['speed'] / 1e6:.1f} MB/s", "Pause", "pause"
        return "Waiting for iCloud to respond", "Pause", "pause"
    again = _soon(status)
    if state == "offline":
        return f"Trying again {again or 'when you reconnect'}", "Try now", "sync_now"
    if state == "error":
        return f"Trying again {again}" if again else "", "Try now", "sync_now"
    if state == "gaming":
        return "Carries on when the game closes", None, None
    if state == "paused":
        return "Nothing syncs until you resume", "Resume", "resume"
    return "", None, None

def headline(status):
    """(title, details) for the progress panel in any state."""
    state = status["state"]
    if state == "syncing":
        return progress_text(status)
    return {"offline": ("Waiting for a connection", ""), "paused": ("Syncing is paused", ""), "gaming": ("Paused while you play", ""),
            "error": ("Syncing isn't working", (status.get("message") or "").split("\n")[0][:160])}.get(state, ("", ""))

def next_check(status):
    again = _soon(status) if status["state"] == "idle" else ""
    return f"Next check {again}" if again else ""

def how_far(status):
    """A running sync in one line."""
    return ", ".join(filter(None, progress_text(status)))

def ago(iso):
    if not iso:
        return "Not synced yet"
    minutes = int((datetime.now().astimezone() - datetime.fromisoformat(iso)).total_seconds() // 60)
    for length, word in ((1440, "day"), (60, "hour"), (1, "minute")):
        if minutes >= length:
            n = minutes // length
            return f"Last synced {n} {word}{'s' if n > 1 else ''} ago"
    return "Synced just now"
