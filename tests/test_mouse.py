"""The window with a simulated mouse, on a headless GNOME screen with its own D-Bus, apart from the desktop.
Needs mutter and a dbus-daemon (on the system, or the one in the GNOME Flatpak runtime); skipped without them."""
import glob, os, shutil, subprocess, sys, tempfile, time, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

def find_dbus():
    """A command that runs dbus-daemon: the system's, or the Flatpak runtime's with its own libraries."""
    if shutil.which("dbus-daemon"):
        return [shutil.which("dbus-daemon")]
    for daemon in sorted(glob.glob("/var/lib/flatpak/runtime/org.gnome.Platform/x86_64/*/*/files/bin/dbus-daemon"), reverse=True):
        files = Path(daemon).parent.parent
        loader = files / "lib/x86_64-linux-gnu/ld-linux-x86-64.so.2"
        if loader.exists():
            return [str(loader), "--library-path", str(files / "lib/x86_64-linux-gnu"), daemon]
    return None

DBUS = find_dbus()

@unittest.skipUnless(DBUS and shutil.which("mutter"), "needs mutter and dbus-daemon")
class MouseTest(unittest.TestCase):
    def run_scenario(self, scenario):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        runtime = Path(tmp, "run"); runtime.mkdir(mode=0o700)
        conf = Path(tmp, "bus.conf"); sock = Path(tmp, "bus.sock")
        conf.write_text(f"""<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN" "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig><type>session</type><listen>unix:path={sock}</listen><auth>EXTERNAL</auth>
<policy context="default"><allow send_destination="*" eavesdrop="true"/><allow eavesdrop="true"/><allow own="*"/></policy></busconfig>""")
        env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS")}
        env.update(XDG_RUNTIME_DIR=str(runtime), DBUS_SESSION_BUS_ADDRESS=f"unix:path={sock}", GTK_A11Y="none", GSETTINGS_BACKEND="memory",
                   XDG_CONFIG_HOME=os.environ.get("MOUSE_CONFIG", tmp), XDG_CACHE_HOME=tmp, HOME=tmp, XDG_DATA_HOME=str(Path(tmp, "data")), PYTHONPATH=str(ROOT))
        procs = [subprocess.Popen([*DBUS, f"--config-file={conf}", "--nofork"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)]
        try:
            for _ in range(50):
                if sock.exists(): break
                time.sleep(.1)
            procs.append(subprocess.Popen(["mutter", "--headless", "--wayland", "--no-x11", *["--virtual-monitor", "1200x800"] * (2 if scenario in ("out", "clipboard", "cut") else 1),
                                           "--wayland-display", "wl-mouse"], env=env, stdout=subprocess.DEVNULL, stderr=open(Path(tmp, "mutter.log"), "w")))
            for _ in range(50):
                if (runtime / "wl-mouse").exists(): break
                time.sleep(.2)
            run = subprocess.run([sys.executable, str(ROOT / "tests/mouse_child.py"), tmp, scenario], capture_output=True, text=True,
                                 timeout=60, env={**env, "WAYLAND_DISPLAY": "wl-mouse", "GDK_BACKEND": "wayland"})
        finally:
            for p in reversed(procs):
                p.terminate(); p.wait()
        said = "\n".join(l for l in run.stderr.splitlines() if l.strip() and "frame_timings" not in l)
        self.assertEqual((run.returncode, said), (0, ""), said[-3000:])
        lines = Path(tmp, f"{scenario}.log").read_text().splitlines()
        if scenario in ("files", "out", "clipboard", "cut"):
            if os.environ.get("MOUSE_SHOTS"):
                print("\n".join(lines))
                for picture in Path(tmp).glob("in-*.png"): shutil.copy(picture, os.environ["MOUSE_SHOTS"])
            return next(eval(l[6:]) for l in lines if l.startswith("calls ")), Path(tmp)
        if scenario == "buttons":
            if os.environ.get("MOUSE_SHOTS"):       # a folder to keep the pictures in
                for name in ("hover", "plain", "pointed"): shutil.copy(Path(tmp, name + ".png"), os.environ["MOUSE_SHOTS"])
            return dict(l.split(" ", 1) for l in lines)
        shots = {l.split()[1]: l.split()[2:] for l in lines if l.startswith("shot ")}
        calls = next(eval(l[6:]) for l in lines if l.startswith("calls "))
        picked = next(eval(l[7:]) for l in lines if l.startswith("picked "))
        return shots, calls, picked, Path(tmp)

    def test_box_picks_what_it_touches_and_stays_visible(self):
        shots, calls, picked, tmp = self.run_scenario("box")
        self.assertEqual(picked, ["Work/Plan.docx", "Work/Report.pdf", "Work/Slides.key"])   # not the folder whose cell it starts in
        self.assertEqual(shots["over"][1], "True")              # the box is drawn while dragging
        self.assertLessEqual(int(shots["end"][2]), 6)            # the selection changes only as items are reached
        self.assertEqual(calls, [])

    def test_dragging_one_of_the_picked_moves_them_all(self):
        shots, calls, picked, tmp = self.run_scenario("drag")
        self.assertEqual(calls, [("paste", (["Work/Plan.docx", "Work/Report.pdf"], "Work/Clients", True))])
        self.assertEqual(shots["over"][1], "False")             # dragging files draws no box

    def test_window_buttons_are_on_the_right_and_work(self):
        said = self.run_scenario("buttons")
        self.assertEqual(eval(said["buttons"]), ["minimize", "maximize", "close"])     # left to right
        self.assertEqual(said["apart"], "[23, 23]")            # as in Finder, whatever the desktop's theme adds
        self.assertEqual(said["maximized"], "False")

    def test_files_dragged_in_from_another_app_are_added(self):
        calls, tmp = self.run_scenario("files")
        names = ("One.txt", "Two words é.txt")
        self.assertEqual(calls, [("upload", (f"{tmp}/{n}", folder)) for folder in ("Work", "Work/Clients", "Work/Clients", "") for n in names])

    def test_dragging_out_gives_copies_and_leaves_the_originals(self):
        calls, tmp = self.run_scenario("out")
        inside = lambda folder: {str(p.relative_to(folder)): p.read_text() for p in folder.rglob("*") if p.is_file()}
        files = {n: n for n in ("Plan.docx", "Report.pdf", "Clients/Inside/deep é.txt")}
        self.assertEqual(inside(tmp / "desktop"), files)     # the files, not a .txt of their paths
        self.assertEqual(inside(tmp / "drive"), files)       # though the other app moved what it got
        self.assertEqual(calls, [])

    def test_copy_and_paste_between_apps(self):
        calls, tmp = self.run_scenario("clipboard")
        inside = lambda folder: {str(p.relative_to(folder)): p.read_text() for p in folder.rglob("*") if p.is_file()}
        files = {n: n for n in ("Plan.docx", "Report.pdf", "Clients/Inside/deep é.txt")}
        self.assertIn("offered [False, True]", (tmp / "clipboard.log").read_text())
        self.assertEqual(inside(tmp / "desktop"), files)
        self.assertEqual(inside(tmp / "drive"), files)
        self.assertEqual(calls, [("upload", (str(tmp / "One é.txt"), "Work/Clients")),
                                 ("paste", (["Work/Clients", "Work/Plan.docx", "Work/Report.pdf"], "Family", False))])

    def test_cut_and_paste_moves_between_apps(self):
        calls, tmp = self.run_scenario("cut")
        self.assertEqual(calls, [("upload", (str(tmp / "One é.txt"), "Work"))])
        said = (tmp / "cut.log").read_text()
        self.assertIn("before pasting [True, ['Clients', 'Plan.docx', 'Report.pdf']]", said)      # cutting alone moves nothing
        self.assertFalse((tmp / "One é.txt").exists())
        self.assertEqual([p.name for p in (tmp / "data/Trash/files").iterdir()], ["One é.txt"])   # not gone for good
        self.assertEqual(sorted(p.name for p in (tmp / "desktop").iterdir()), ["Plan.docx"])
        self.assertEqual(sorted(p.name for p in (tmp / "drive").iterdir()), ["Clients", "Report.pdf"])
