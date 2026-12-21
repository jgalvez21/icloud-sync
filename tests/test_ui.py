"""The real window on an off-screen display."""
import os, shutil, subprocess, sys, tempfile, time, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

@unittest.skipUnless(shutil.which("gtk4-broadwayd"), "needs gtk4-broadwayd")
class WindowTest(unittest.TestCase):
    def test_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = subprocess.Popen(["gtk4-broadwayd", "--address", "127.0.0.1", "--port", "8190", ":190"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                time.sleep(.5)
                env = {**os.environ, "GDK_BACKEND": "broadway", "BROADWAY_DISPLAY": ":190", "GSK_RENDERER": "cairo",
                       "XDG_CONFIG_HOME": tmp, "XDG_CACHE_HOME": tmp, "PYTHONPATH": str(ROOT)}
                run = subprocess.run([sys.executable, str(ROOT / "tests/ui_child.py"), tmp], env=env, capture_output=True, text=True, timeout=55)
            finally:
                server.terminate(); server.wait()
        print(run.stdout)
        said = "\n".join(l for l in run.stderr.splitlines() if "frame_timings" not in l and l.strip())
        self.assertEqual((run.returncode, said), (0, ""), said[-3000:])
