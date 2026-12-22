"""Run every test module in its own process, a few at a time."""
import os, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

def run(name):
    try:
        p = subprocess.run([sys.executable, "-m", "unittest", f"tests.{name}"], cwd=ROOT,
                           capture_output=True, text=True, timeout=240)
        return name, p.returncode, p.stderr + p.stdout
    except subprocess.TimeoutExpired:
        return name, 1, "timed out after 240s"

names = sys.argv[1:] or sorted(p.stem for p in (ROOT / "tests").glob("test_*.py"))
with ThreadPoolExecutor(max(1, min(4, (os.cpu_count() or 2) // 2))) as pool:
    results = list(pool.map(run, names))
for name, code, out in results:
    print(f"{'ok  ' if code == 0 else 'FAIL'} {name}: {out.strip().splitlines()[-1] if out.strip() else ''}")
    if code:
        print(out)
sys.exit(any(code for _, code, _ in results))
