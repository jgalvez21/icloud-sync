import shutil, tempfile, unittest
from pathlib import Path
from icloud_sync.rclone import Rclone

BINARY = shutil.which("rclone") or str(Path.home() / ".local/bin/rclone")

class RcloneCase(unittest.TestCase):
    """A real rclone working only on temporary local folders."""
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ics-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.rc = Rclone(BINARY, self.tmp / "rclone.conf", self.tmp / "run", "test-key",
                         cache_dir=self.tmp / "cache")
        self.addCleanup(self.rc.stop)
