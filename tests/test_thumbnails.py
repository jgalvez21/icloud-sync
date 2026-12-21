import os, tempfile, threading, time, unittest
from pathlib import Path
from PIL import Image
from icloud_sync.ui.thumbnails import Thumbnailer, make

class ThumbnailTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup); self.d = Path(d.name)
        self.t = Thumbnailer(self.d / "cache", later=lambda f, *a: f(*a)); self.addCleanup(self.t.stop)

    def photo(self, name="é 1.jpg", size=(4000, 3000), **save):
        p = self.d / name; Image.effect_noise((size[0] // 8, size[1] // 8), 60).convert("RGB").resize(size).save(p, **save); return p

    def ask(self, path, version="1", wait=5):
        got, done = [], threading.Event()
        self.t.request(str(path), version, lambda r: (got.append(r), done.set()))
        self.assertTrue(done.wait(wait)); return got[0]

    def test_photo_is_scaled(self):
        out = self.ask(self.photo())
        with Image.open(out) as i: self.assertEqual(i.size, (256, 192))

    def test_sideways_phone_photo_is_turned(self):
        exif = Image.Exif(); exif[0x0112] = 6
        with Image.open(self.ask(self.photo(exif=exif))) as i: self.assertEqual(i.size, (192, 256))

    def test_second_time_uses_the_saved_one_and_changes_refresh(self):
        p = self.photo(); a = self.ask(p); stamp = os.stat(a).st_mtime_ns
        self.assertEqual(self.ask(p), a); self.assertEqual(os.stat(a).st_mtime_ns, stamp)
        self.assertNotEqual(self.ask(p, "2"), a)

    def test_broken_file_gives_none_and_is_not_retried(self):
        p = self.d / "bad.jpg"; p.write_bytes(b"\xff\xd8 not a photo")
        self.assertIsNone(self.ask(p)); p.unlink(); self.assertIsNone(self.ask(p))
        self.photo("bad.jpg"); self.assertIsNone(self.ask(p))
        out = self.t.saved(str(p), "1")[0]; os.utime(out, (1, 1)); self.assertIsNotNone(self.ask(p))      # a day later

    def test_newest_request_first_and_cancel(self):
        gate, order = threading.Event(), []
        t = Thumbnailer(self.d / "c2", workers=1, later=lambda f, *a: f(*a), maker=lambda p, o: (gate.wait(5), order.append(Path(p).name), False)[2])
        self.addCleanup(t.stop)
        real = t.request
        def request(name, *rest): (self.d / name).touch(); return real(str(self.d / name), *rest)
        t.request = request
        t.request("first", "1", lambda r: None); time.sleep(.1)
        t.request("old", "1", lambda r: None); gone = t.request("gone", "1", lambda r: order.append("called")); t.request("new", "1", lambda r: None)
        t.cancel(gone); gate.set()
        end = time.time() + 5
        while len(order) < 3 and time.time() < end: time.sleep(.01)
        time.sleep(.05); self.assertEqual(order, ["first", "new", "old"])

    def test_pdf_shows_its_first_page(self):
        from icloud_sync.ui.demo import sample_pdf
        p = self.d / "-a b.PDF"; p.write_bytes(sample_pdf())
        with Image.open(self.ask(p)) as i: self.assertEqual(i.size[1], 256); self.assertLess(i.convert("L").getextrema()[0], 200)

    def test_missing_file_is_tried_again_later(self):
        p = self.d / "later.jpg"; self.assertIsNone(self.ask(p)); self.photo("later.jpg"); self.assertIsNotNone(self.ask(p))
