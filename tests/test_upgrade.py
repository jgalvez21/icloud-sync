"""Quitting in the middle of a sync, then carrying on, including with a newer version of the app."""
import os, signal, subprocess, sys, tempfile, time, unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tests.helpers import BINARY

ROOT = Path(__file__).resolve().parent.parent

def tree(d): return {f.relative_to(d).as_posix(): f.read_bytes() for f in Path(d).rglob("*") if f.is_file()}

def run(lib, top, job): return subprocess.Popen([sys.executable, str(ROOT / "tests/run_core.py"), str(lib), str(top), job, str(BINARY)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)

def finish(lib, top, conflicts=False):
    out = run(lib, top, "finish").communicate(timeout=50)[0]; assert "END idle  []" in out and ("NOTIFY conflicts" in out) == conflicts and out.count("NOTIFY") - out.count("NOTIFY synced") == conflicts, out[-1500:]

def quit_halfway(process, how, halfway):
    end = time.time() + 20
    while not halfway():
        assert process.poll() is None and time.time() < end, "never got halfway"; time.sleep(.01)
    if how == "quit": process.terminate()
    else: os.killpg(process.pid, signal.SIGKILL)        # as in a power cut
    process.wait(20)

def scenario(lib, stage, how):
    with tempfile.TemporaryDirectory(prefix="ics-up-") as d:
        top = Path(d); cloud, local = top / "cloud", top / "local"; (cloud / "Docs").mkdir(parents=True)
        for i in range(40): (cloud / "Docs" / f"é {i}.bin").write_bytes(os.urandom(150_000))
        for i in range(10): (cloud / f"top{i}").write_text(f"top {i}")
        here = lambda pattern: sum(1 for _ in local.rglob(pattern))
        kept = False
        if stage == "first":
            quit_halfway(run(lib, top, "first"), how, lambda: 3 <= here("é*.bin") < 30)
            got = here("é*.bin"); (cloud / "top1").write_text("edited on iPhone"); (local / "Docs").mkdir(parents=True, exist_ok=True); (local / "Docs/new here.txt").write_text("n")
            want = tree(cloud) | {"Docs/new here.txt": b"n"}
            # Before the first sync has finished there's no record of which copy is newer, so both are kept.
            kept = (local / "top1").exists()
            if kept: want["top1 (conflict from laptop)"] = b"top 1"
        else:
            p = run(lib, top, "first")
            while not (top / "data/sync/good").exists() or here("*") < 51: assert p.poll() is None; time.sleep(.05)
            time.sleep(.3); p.terminate(); p.wait(20)
            finish(lib, top)
            for i in range(20): (cloud / "Docs" / f"down {i}.bin").write_bytes(os.urandom(150_000)); (local / f"up {i}.bin").write_bytes(os.urandom(150_000))
            (local / "top2").unlink(); (local / "top3").rename(local / "Docs/top3"); (cloud / "top4").unlink(); (cloud / "Docs/é 5.bin").write_bytes(os.urandom(160_000))
            want = tree(cloud) | {k: v for k, v in tree(local).items() if k.startswith("up")}
            del want["top2"]; want["Docs/top3"] = want.pop("top3")
            quit_halfway(run(lib, top, "again"), how, lambda: 2 <= here("down*.bin") + len(list(cloud.glob("up*.bin"))) < 35)
            got = here("down*.bin") + len(list(cloud.glob("up*.bin")))
            (local / "top6").unlink(); del want["top6"]     # and something changed while it was off
        had = {f: f.stat().st_ino for f in local.rglob("*.bin") if f.stat().st_size and f.relative_to(local).as_posix() in want and f.read_bytes() == want[f.relative_to(local).as_posix()]}
        finish(ROOT, top, kept)
        again = [f.name for f, inode in had.items() if f.stat().st_ino != inode]; assert had and not again, f"downloaded again: {again}"
        for side in (local, cloud):
            have = tree(side)
            assert have == want, (stage, how, side.name, "extra", sorted(set(have) - set(want)), "missing", sorted(set(want) - set(have)), "different", [k for k in want if k in have and have[k] != want[k]])
        return got

class UpgradeTest(unittest.TestCase):
    def test_quit_and_carry_on(self):
        with tempfile.TemporaryDirectory(prefix="ics-old-") as old:
            versions = {"this version": ROOT}
            from icloud_sync import __version__
            for deb in sorted((ROOT / "dist").glob("icloud-sync_*.deb")):
                name = deb.name.split("_")[1]
                if name != __version__:
                    subprocess.check_call(["dpkg-deb", "-x", str(deb), f"{old}/{name}"]); versions[name] = Path(old, name, "usr/lib/icloud-sync")
            jobs = [(n, s, h) for n in versions for s in ("first", "later") for h in ("quit", "power cut")]
            def one(job):
                try: return job, f"stopped after {scenario(versions[job[0]], job[1], job[2])} files", True
                except Exception as e: return job, f"{type(e).__name__}: {e}", False
            with ThreadPoolExecutor(5) as pool: results = list(pool.map(one, jobs))
        for job, text, ok in results: print("ok  " if ok else "BAD ", *job, "|", text[:900])
        self.assertTrue(all(r[2] for r in results))
