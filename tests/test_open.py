"""Files open in the app you've set as default for their type, without asking each time."""
import os, subprocess, sys, tempfile, textwrap, unittest
from pathlib import Path

CHILD = textwrap.dedent('''
    import sys
    import gi; gi.require_version("Gtk", "4.0")
    from gi.repository import GLib
    from icloud_sync.ui.opener import open_file
    asked = []
    loop = GLib.MainLoop()
    open_file(None, sys.argv[1], ask=lambda path: asked.append(path), failed=lambda: asked.append("failed"))
    GLib.timeout_add(1500, loop.quit); loop.run()
    print("asked" if asked else "direct", asked)
''')

class OpenTest(unittest.TestCase):
    def run_child(self, data, path):
        env = {**os.environ, "XDG_DATA_HOME": str(data / "data"), "XDG_CONFIG_HOME": str(data / "config"),
               "XDG_DATA_DIRS": str(data / "none"), "XDG_CONFIG_DIRS": str(data / "none"), "GTK_A11Y": "none"}
        return subprocess.run([sys.executable, "-c", CHILD, str(path)], env=env, capture_output=True, text=True, timeout=30,
                              cwd=Path(__file__).parent.parent)

    def test_default_app_opens_it_without_asking(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d); apps = d / "data" / "applications"; apps.mkdir(parents=True); (d / "config").mkdir()
            opened = d / "opened"
            (apps / "fake-viewer.desktop").write_text(f"[Desktop Entry]\nType=Application\nName=Fake\n"
                                                      f"Exec=sh -c 'echo %f > {opened}'\nMimeType=text/plain;\n")
            (d / "config" / "mimeapps.list").write_text("[Default Applications]\ntext/plain=fake-viewer.desktop\n")
            note = d / "note.txt"; note.write_text("hi")
            run = self.run_child(d, note)
            self.assertIn("direct", run.stdout, run.stderr[-2000:])
            for _ in range(50):
                if opened.exists(): break
                import time; time.sleep(0.1)
            self.assertEqual(opened.read_text().strip(), str(note))

    def test_asks_only_when_there_is_no_default(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d); (d / "data").mkdir(); (d / "config").mkdir()
            odd = d / "thing.zzqq"; odd.write_bytes(b"\0\1\2")
            run = self.run_child(d, odd)
            self.assertIn("asked", run.stdout, run.stderr[-2000:])
