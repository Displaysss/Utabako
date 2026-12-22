import contextlib
import io
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

from app.cli.main import main
from app.core import settings as settings_mod
from app.gui.theme import background as bg
from tests.helpers import TempHome


def make_photo(path: Path, size=(800, 500)) -> Path:
    img = Image.new("RGB", size, (30, 90, 160))
    d = ImageDraw.Draw(img)
    for i in range(0, size[0], 40):
        d.rectangle((i, 0, i + 19, size[1]), fill=(250, 250, 250))
    img.save(path)
    return path


def detail(img: Image.Image) -> float:
    px = list(img.convert("L").crop((0, 50, img.width, 51)).tobytes())
    return sum(abs(a - b) for a, b in zip(px, px[1:])) / (len(px) - 1)


class SpecAndSizeTest(unittest.TestCase):
    def test_normalized(self):
        s = bg.BackgroundSpec("neon", "  a.jpg ", 99, 5).normalized()
        self.assertEqual((s.mode, s.image, s.blur, s.dim), ("dark", "a.jpg", 40, 0.8))
        s = bg.BackgroundSpec("light", "", -3, -1).normalized()
        self.assertEqual((s.blur, s.dim), (0, 0.0))

    def test_bucket_rounds_up_to_the_grid_and_keeps_the_shape(self):
        self.assertEqual(bg.bucket(1200, 760), (1280, 800))
        self.assertEqual(bg.bucket(1190, 750), (1280, 800))
        self.assertEqual(bg.bucket(1, 1), (160, 160))

    def test_big_windows_are_capped(self):
        w, h = bg.bucket(3840, 2160)
        self.assertLessEqual(max(w, h), bg.MAX_SIDE)
        self.assertAlmostEqual(w / h, 3840 / 2160, delta=0.1)


class RenderTest(unittest.TestCase):
    def test_gradient_has_the_design_colours(self):
        dark = bg.render_gradient("dark", (1200, 760))
        self.assertEqual(dark.size, (1200, 760))
        self.assertEqual(dark.getpixel((600, 300)), (10, 15, 30))
        r, g, b = dark.getpixel((144, 137))
        self.assertGreater(g, r + 20)
        self.assertGreater(g, 60)
        r, g, b = dark.getpixel((1056, 167))
        self.assertGreater(r, g + 20)
        r, g, b = dark.getpixel((660, 759))
        self.assertGreater(b, g + 20)

    def test_glows_fade_out_without_a_hard_edge(self):
        dark = bg.render_gradient("dark", (1200, 760))
        edge = 0.7 * 520
        just_inside = dark.getpixel((round(0.12 * 1200 + edge - 3), round(0.18 * 760)))
        base = (10, 15, 30)
        self.assertLessEqual(max(abs(a - b) for a, b in zip(just_inside, base)), 2)

    def test_light_gradient(self):
        light = bg.render_gradient("light", (1200, 760))
        self.assertEqual(light.getpixel((600, 300)), (233, 242, 246))

    def test_unknown_mode_is_dark(self):
        self.assertEqual(bg.render_gradient("neon", (200, 200)).getpixel((100, 5)), bg.render_gradient("dark", (200, 200)).getpixel((100, 5)))

    def test_glows_scale_with_the_window(self):
        small = bg.render_gradient("dark", (600, 380))
        r, g, b = small.getpixel((72, 68))
        self.assertGreater(g, r + 20)

    def test_picture_is_cropped_to_cover_blurred_and_dimmed(self):
        with tempfile.TemporaryDirectory() as tmp:
            photo = make_photo(Path(tmp) / "p.png", (800, 500))
            sharp = bg.render_image(photo, "dark", (640, 640), 0, 0)
            self.assertEqual(sharp.size, (640, 640))
            blurred = bg.render_image(photo, "dark", (640, 640), 40, 0)
            self.assertLess(detail(blurred), detail(sharp) / 3)
            dimmed = bg.render_image(photo, "dark", (640, 640), 0, 0.8)
            self.assertLess(sum(dimmed.getpixel((5, 5))), sum(sharp.getpixel((5, 5))))
            light = bg.render_image(photo, "light", (640, 640), 0, 0.8)
            self.assertGreater(sum(light.getpixel((5, 5))), sum(dimmed.getpixel((5, 5))))

    def test_a_missing_or_damaged_picture_raises_for_the_caller(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(OSError):
                bg.render_image(Path(tmp) / "none.jpg", "dark", (100, 100), 0, 0)
            bad = Path(tmp) / "bad.jpg"
            bad.write_bytes(b"not a picture")
            with self.assertRaises(OSError):
                bg.render_image(bad, "dark", (100, 100), 0, 0)


class CacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cache = bg.BackgroundCache(self.root / "cache")
        self.photo = make_photo(self.root / "p.png")

    def test_key_follows_everything_that_changes_the_picture(self):
        size = (1280, 800)
        base = bg.BackgroundSpec("dark", str(self.photo), 18, 0.25)
        k = bg.cache_key(base, size)
        self.assertEqual(k, bg.cache_key(base, size))
        for other in (bg.BackgroundSpec("light", str(self.photo), 18, 0.25), bg.BackgroundSpec("dark", str(self.photo), 19, 0.25),
                      bg.BackgroundSpec("dark", str(self.photo), 18, 0.3), bg.BackgroundSpec("dark", "", 18, 0.25)):
            self.assertNotEqual(k, bg.cache_key(other, size))
        self.assertNotEqual(k, bg.cache_key(base, (1440, 800)))
        os.utime(self.photo, (1, 1))
        self.assertNotEqual(k, bg.cache_key(base, size))

    def test_gradient_ignores_blur_and_dim(self):
        self.assertEqual(bg.cache_key(bg.BackgroundSpec("dark", "", 5, 0.1), (160, 160)), bg.cache_key(bg.BackgroundSpec("dark", "", 30, 0.7), (160, 160)))

    def test_ensure_makes_the_file_once(self):
        spec = bg.BackgroundSpec("dark", str(self.photo))
        first = self.cache.ensure(spec, (1200, 760))
        self.assertTrue(first.exists())
        self.assertEqual(Image.open(first).size, (1280, 800))
        with mock.patch.object(bg, "render_image", side_effect=AssertionError("rendered again")):
            self.assertEqual(self.cache.ensure(spec, (1190, 750)), first)
        self.assertEqual(len(list((self.root / "cache").glob("*.tmp"))), 0)

    def test_gradient_is_cached_too(self):
        p = self.cache.ensure(bg.BackgroundSpec("light"), (1200, 760))
        self.assertTrue(p.exists())

    def test_a_missing_picture_gives_none_not_an_error(self):
        self.assertIsNone(self.cache.ensure(bg.BackgroundSpec("dark", str(self.root / "gone.jpg")), (800, 600)))

    def test_a_damaged_picture_gives_none_and_leaves_no_file(self):
        bad = self.root / "bad.jpg"
        bad.write_bytes(b"\x00\x01nope")
        self.assertIsNone(self.cache.ensure(bg.BackgroundSpec("dark", str(bad)), (800, 600)))
        self.assertEqual(list((self.root / "cache").glob("bg-*")), [])

    def test_old_files_are_cleaned(self):
        for i in range(bg.KEEP_FILES + 5):
            p = self.cache.ensure(bg.BackgroundSpec("dark", "", blur=i), (160 * (i + 1), 160))
            os.utime(p, (1000 + i, 1000 + i))
        self.cache.ensure(bg.BackgroundSpec("light"), (160, 160))
        self.assertLessEqual(len(list((self.root / "cache").glob("bg-*.jpg"))), bg.KEEP_FILES)

    def test_a_used_file_is_kept_over_an_unused_one(self):
        old = self.cache.ensure(bg.BackgroundSpec("dark"), (160, 160))
        os.utime(old, (1, 1))
        self.cache.ensure(bg.BackgroundSpec("dark"), (160, 160))
        self.assertGreater(old.stat().st_mtime, 1000)

    def test_rendering_speed_is_reasonable(self):
        t = time.monotonic()
        self.cache.ensure(bg.BackgroundSpec("dark", str(self.photo)), (1920, 1080))
        self.assertLess(time.monotonic() - t, 3.0)


class SettingsTest(unittest.TestCase):
    def test_defaults_and_ranges(self):
        s = settings_mod.Settings()
        self.assertEqual((s.background_image, s.background_blur, s.background_dim), ("", 18, 0.25))
        self.assertEqual(settings_mod.Settings.coerce("background_blur", "25"), 25)
        self.assertEqual(settings_mod.Settings.coerce("background_dim", "0.5"), 0.5)
        for key, bad in (("background_blur", "41"), ("background_dim", "0.9"), ("background_dim", "x")):
            with self.assertRaises(settings_mod.SettingsError):
                settings_mod.Settings.coerce(key, bad)
        self.assertEqual(settings_mod.Settings.coerce("background_image", "  C:\\a b\\x.jpg "), "C:\\a b\\x.jpg")


class CliTest(TempHome):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_background_gradient_and_picture(self):
        p = Path(self.home) / "a.png"
        code, out, _ = self.run_cli("theme", "background", "--mode", "light", "--size", "800x500", "--out", str(p))
        self.assertEqual(code, 0)
        self.assertEqual(Image.open(p).size, bg.bucket(800, 500))
        photo = make_photo(Path(self.home) / "ph.png")
        code, out, _ = self.run_cli("theme", "background", "--image", str(photo), "--blur", "10", "--out", str(p))
        self.assertEqual(code, 0)
        self.assertIn("picture", out)

    def test_background_problems_are_said(self):
        code, _, err = self.run_cli("theme", "background", "--image", str(Path(self.home) / "none.jpg"))
        self.assertEqual(code, 1)
        self.assertIn("cannot use", err)
        code, _, err = self.run_cli("theme", "background", "--size", "big")
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
