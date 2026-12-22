import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image
from scripts.test_seo import server
import image_variants as media


class ImageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        uploads = patch.object(server, "UPLOAD_DIR", self.root)
        uploads.start()
        self.addCleanup(uploads.stop)
        self.key = "/src/assets/uploads/photo.png"
        self.path = self.root / "photo.png"

    def run_worker(self):
        return media.optimize([self.key, "." + self.key], server.local_image_path, self.root)

    def test_sizes_orientation_alpha_and_rebuild(self):
        image = Image.new("RGBA", (1200, 900), (80, 120, 140, 120))
        exif = image.getexif()
        exif[274] = 6
        image.save(self.path, exif=exif, compress_level=0)
        original = self.path.read_bytes()
        self.assertEqual(server.media_src("." + self.key), self.key)
        self.assertEqual(self.run_worker(), (1, 0))
        for kind, size in (("full", (900, 1200)), ("card", (576, 768)), ("thumb", (120, 160))):
            url = server.media_src("." + self.key, kind)
            self.assertTrue(url.startswith(media.PUBLIC_PREFIX))
            path = server.local_image_path(url)
            self.assertLess(path.stat().st_size, len(original))
            with Image.open(path) as variant:
                self.assertEqual(variant.size, size)
                self.assertEqual(variant.getpixel((0, 0))[3], 120)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.run_worker(), (0, 0))
        path.unlink()
        self.assertEqual(self.run_worker(), (1, 0))
        self.assertTrue(path.exists())
        image.save(self.path)
        self.assertEqual(self.run_worker(), (1, 0))
        self.assertNotEqual(server.media_src(self.key, "thumb"), url)

    def test_mpo_uses_primary_photo(self):
        main = Image.new("RGB", (1200, 900), "red")
        main.save(self.path, "MPO", save_all=True, append_images=[Image.new("RGB", main.size, "blue")])
        with Image.open(self.path) as src:
            self.assertEqual(src.format, "MPO")
        self.assertEqual(self.run_worker(), (1, 0))
        self.assertEqual(self.run_worker(), (0, 0))
        with Image.open(server.local_image_path(server.media_src(self.key, "thumb"))) as thumb:
            self.assertEqual(thumb.size, (160, 120))
            self.assertGreater(thumb.getpixel((0, 0))[0], 200)

    def test_animation_and_small_webp_keep_original(self):
        for fmt in ("GIF", "WEBP"):
            first = Image.new("RGB", (40, 50), "red")
            options = dict(save_all=True, append_images=[Image.new("RGB", first.size, "blue")]) if fmt == "GIF" else {}
            first.save(self.path, fmt, **options)
            self.assertEqual(self.run_worker(), (1, 0))
            for kind in media.SIZES:
                self.assertEqual(server.media_src(self.key, kind), self.key)
