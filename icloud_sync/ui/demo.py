"""Sample data, so the window can be tried and tested without an account."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from gi.repository import GdkPixbuf, GLib
from ..errors import explain

NOW = datetime.now(timezone.utc)
def item(path, size=None, status="cloud", hours=1):
    return {"path": path, "name": path.rsplit("/")[-1], "is_dir": size is None, "size": size or 0, "status": status,
            "modified": (NOW - timedelta(hours=hours)).isoformat()}

def sample_pdf(pages=2):
    lines = "".join(f"0 -24 Td (Sample text on line {n} of this lease.) Tj " for n in range(20))
    text = f"BT /F 30 Tf 60 760 Td (Lease agreement) Tj /F 14 Tf 0 -20 Td {lines}ET"
    kids = " ".join(f"{n + 4} 0 R" for n in range(pages))
    parts = ["<</Type/Catalog/Pages 2 0 R>>", f"<</Type/Pages/Count {pages}/Kids[{kids}]/MediaBox[0 0 595 842]"
             "/Resources<</Font<</F<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>>>>>>>",
             f"<</Length {len(text)}>>stream\n{text}\nendstream", *["<</Type/Page/Parent 2 0 R/Contents 3 0 R>>"] * pages]
    return ("%PDF-1.4\n" + "".join(f"{n} 0 obj{p}endobj\n" for n, p in enumerate(parts, 1)) + "trailer<</Root 1 0 R>>").encode()

FILES = {"": [item("Family", hours=50), item("Pages", hours=300), item("Work", status="synced", hours=2),
              item("Beach.jpg", 2_400_000, hours=30), item("Budget 2027.xlsx", 48_000), item("Lease agreement.pdf", 910_000, hours=700),
              item("Notes.txt", 1_200), item("Voice memo.m4a", 5_100_000), item("Trip.mov", 88_000_000), item("Old photos.zip", 120_000_000)],
         "Work": [item("Work/Clients", status="synced"), item("Work/Plan.docx", 31_000, "synced"),
                  item("Work/Report.pdf", 220_000, "waiting"), item("Work/Slides.key", 9_000_000, "problem"),
                  item("Work/Plan (conflict from laptop).docx", 30_500, "synced")],
         "Work/Clients": [item("Work/Clients/Acme.txt", 420, "synced")], "Family": [], "Pages": []}

class DemoService:
    def __init__(self, **status):
        self.state = {"state": "idle", "message": "", "days_left": 23, "last_sync": (NOW - timedelta(minutes=2)).isoformat(),
                      "conflicts": 1, "skipped": ["Slides.key"], "ignored": 1, "sync_path": "Work", "local_path": "/home/you/Work", "selection": None, "can_delete": True, "recovered": "", "progress": None, "next_try": None, **status}
        self.fail, self.stale, self.listener, self.calls = None, False, None, []

    def on_changed(self, callback): self.listener = callback

    def push(self, **status):
        self.state.update(status)
        if self.listener: self.listener(dict(self.state))

    def call(self, method, *args, done=None, failed=None):
        self.calls.append((method, args))
        def later():
            if self.fail and method in ("list", "search"):
                failed and failed(*self.fail)
                return False
            try:
                result = getattr(self, "do_" + method, lambda *a: None)(*args)
            except Exception as e:
                failed and failed(explain(e), "other")
                return False
            done and done(result)
            return False
        GLib.timeout_add(20, later)

    def flush(self): pass
    def do_peek(self, path): return None
    def do_fetch(self, path, *_): return self.do_open(path)
    def do_status(self): return dict(self.state)
    def do_skipped_items(self):
        return {"items": [{"path": "Work/Slides.key", "name": "Slides.key", "folder": "Work", "at": 1797889564,
                           "why": "iCloud sends a different size than it lists. This happens with some GarageBand, Pages and Keynote files."}]
                          if self.state["skipped"] else [],
                "ignored": [{"path": "Old/Song.band", "name": "Song.band", "folder": "Old"}] if self.state.get("ignored") else []}
    def do_paste(self, paths, folder, cut): return {"done": len(paths), "failed": []}
    def do_ignore(self, paths): self.push(skipped=[], ignored=1 + len(paths))
    def do_unignore(self, paths): self.push(ignored=0)
    def do_retry(self, paths): pass
    def do_list(self, path): return {"items": FILES.get(path, []), "stale": self.stale}
    def do_search(self, text):
        return {"items": [i for f in FILES.values() for i in f if text.casefold() in i["name"].casefold()], "stale": False}
    def do_recent(self): return {"items": [i for i in FILES["Work"] if not i["is_dir"]], "stale": False}
    def do_conflict_items(self): return {"items": [FILES["Work"][4]], "stale": False}
    def do_open(self, path):
        p = Path(GLib.get_user_cache_dir()) / f"icloud-sync-demo.{path.rsplit('.')[-1]}"
        if p.suffix in (".jpg", ".pdf") and p.exists():
            return {"path": str(p), "read_only": True}
        if p.suffix == ".jpg":
            w, h = 1200, 900
            sky = lambda y: (90 + y // 6, 160 + y // 12, 235) if y < 420 else (30, 130, 170) if y < 610 else (236, 214, 165)
            data = b"".join(bytes(sky(y)) * w for y in range(h))
            GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(data), GdkPixbuf.Colorspace.RGB, False, 8, w, h, w * 3).savev(str(p), "jpeg", [], [])
            return {"path": str(p), "read_only": True}
        if p.suffix == ".pdf":
            p.write_bytes(sample_pdf())
            return {"path": str(p), "read_only": True}
        p.write_text("Sample file from the demo.\n" * 12)
        return {"path": str(p), "read_only": True}
    def do_pause(self): self.push(state="paused")
    def do_resume(self): self.push(state="idle")
    def do_decide(self, _): self.push(state="idle", message="")
    def do_preview_sync(self, path, local, selection=None):
        return {"empty": False, "upload": ["a"], "download": ["b"] * 1240, "differ": ["Plan.docx", "Budget.xlsx"],
                "download_bytes": 5_400_000_000, "free_bytes": 212_000_000_000, "fits": True,
                "free": {"files": 310, "bytes": 2_100_000_000, "kept": 1} if selection else None}
    def do_setup_sync(self, path, local, selection=None, free=False):
        self.push(state="syncing", sync_path=path, local_path=local, selection=selection)
    def do_begin_sign_in(self, *a): return {"kind": "code", "message": "Enter the code shown on your Apple device.", "choices": []}
    def do_answer(self, text):
        if text == "sms": return {"kind": "choose_phone", "message": "Choose a phone number for the code.",
                                  "choices": [["1_sms", "(•••) •••-••11"], ["2_sms", "(•••) •••-••22"]]}
        if text.endswith("_sms"): return {"kind": "sms_code", "message": "Enter the verification code sent to (•••) •••-••11", "choices": []}
        if text == "000000": return {"kind": "error", "message": "Apple didn't accept that code. Check it and try again.", "choices": []}
        self.push(state="idle" if self.state["sync_path"] is not None else "no_folder", days_left=30)
        return {"kind": "done", "message": "", "choices": []}
