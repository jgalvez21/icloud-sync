"""Runs one version of the app without a window: run_core.py LIB FOLDER first|again|finish [bandwidth]"""
import sys, time
from datetime import datetime, timezone
from pathlib import Path
lib, top, job = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
sys.path.insert(0, lib)
from icloud_sync.core import Core
from icloud_sync.rclone import Rclone
from icloud_sync.settings import Settings
rc = Rclone(sys.argv[4], top / "rclone.conf", top / "run", "key", cache_dir=top / "cache")
settings = Settings(top / "settings.json")
if not settings["signed_in"]: settings.update(signed_in=datetime.now(timezone.utc).isoformat())
core = Core(rc, settings, top / "data", base=str(top / "cloud"), machine="laptop", notify=lambda *a: print("NOTIFY", *a, flush=True), online=lambda: True)
if job != "finish":
    rc.start(); rc._post("core/bwlimit", {"rate": "3M"}, 5)
if job == "first": core.setup_sync("", str(top / "local"))
import signal
signal.signal(signal.SIGTERM, lambda *_: (rc.stop(), sys.exit(0)))
print("ready", flush=True)
end = time.time() + 40
while time.time() < end:
    core.tick(); s = core.status()
    if job == "finish" and s["state"] not in ("syncing",) and (s["last_sync"] or s["state"] != "idle"):
        if s["state"] == "idle" and not s.get("_again"):
            core.sync_now(); core.tick(); s = core.status()
        print("END", s["state"], s["message"][:200], s["skipped"], flush=True); break
    time.sleep(.02)
rc.stop()
