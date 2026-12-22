import contextlib
import datetime as dt
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

from app.cli.main import main
from app.core import paths
from app.core import settings as S
from app.gui.theme import albumcolor, appearance, background as bg, engine, lint, tokens
from tests.helpers import TempHome


def two_colour_cover(path: Path | None = None) -> Image.Image:
    img = Image.new("RGB", (200, 200), (20, 20, 20))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 120, 200], fill=(230, 40, 80))
    d.rectangle([120, 0, 170, 200], fill=(40, 120, 230))
    d.rectangle([170, 0, 200, 60], fill=(250, 250, 250))
    if path:
        img.save(path)
    return img


class AppearanceSettingsTest(unittest.TestCase):
    def test_defaults_are_the_design(self):
        s = S.Settings()
        self.assertEqual((s.accent, s.panel_opacity, s.font, s.font_size, s.background_glows), ("#34d9c8", 0.0, "inter", 14, ""))
        self.assertEqual((s.theme, s.auto_light_from, s.auto_dark_from), ("dark", 7, 19))

    def test_accent_is_stored_as_lower_case_six_digit_hex(self):
        for raw, want in (("FF78AA", "#ff78aa"), ("#FF78AA", "#ff78aa"), ("#abc", "#aabbcc"), (" 8a7bff ", "#8a7bff")):
            self.assertEqual(S.Settings.coerce("accent", raw), want)

    def test_a_bad_accent_is_refused_with_a_hint(self):
        for raw in ("nonsense", "#12", "#1234567", "rgb(1,2,3)", ""):
            with self.assertRaises(S.SettingsError) as cm:
                S.Settings.coerce("accent", raw)
            self.assertIn("#34d9c8", str(cm.exception))

    def test_panel_opacity_is_zero_for_the_modes_own_or_between_a_quarter_and_one(self):
        self.assertEqual(S.Settings.coerce("panel_opacity", "0"), 0.0)
        self.assertEqual(S.Settings.coerce("panel_opacity", "0.25"), 0.25)
        self.assertEqual(S.Settings.coerce("panel_opacity", "1"), 1.0)
        for raw in ("0.1", "1.5", "-0.2", "lots"):
            with self.assertRaises(S.SettingsError):
                S.Settings.coerce("panel_opacity", raw)

    def test_background_glows_are_three_colours_or_nothing(self):
        self.assertEqual(S.Settings.coerce("background_glows", ""), "")
        self.assertEqual(S.Settings.coerce("background_glows", "#FFF, #000000 ,123456"), "#ffffff,#000000,#123456")
        self.assertEqual(S.Settings.coerce("background_glows", "#fff #000 #123"), "#ffffff,#000000,#112233")
        for raw in ("#fff,#000", "#fff,#000,#123,#456", "#fff,#000,nope"):
            with self.assertRaises(S.SettingsError):
                S.Settings.coerce("background_glows", raw)

    def test_font_theme_size_and_hours(self):
        self.assertEqual(S.Settings.coerce("font", "Space_Grotesk"), "space_grotesk")
        self.assertEqual(S.Settings.coerce("theme", "AUTO"), "auto")
        self.assertEqual(S.Settings.coerce("font_size", "16"), 16)
        for key, raw in (("font", "comic"), ("font_size", "10"), ("font_size", "21"), ("font_size", "14.5"), ("auto_dark_from", "24"),
                         ("auto_light_from", "-1")):
            with self.assertRaises(S.SettingsError, msg=f"{key}={raw}"):
                S.Settings.coerce(key, raw)

    def test_a_damaged_settings_file_falls_back_per_value(self):
        s = S.Settings.from_dict({"accent": "pink", "panel_opacity": 0.05, "font": "x", "font_size": 99, "background_glows": "a,b", "theme": "auto"})
        self.assertEqual((s.accent, s.panel_opacity, s.font, s.font_size, s.background_glows, s.theme), ("#34d9c8", 0.0, "inter", 14, "", "auto"))

    def test_an_old_settings_file_without_the_new_keys_still_loads(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            path.write_text(json.dumps({"schema_version": 2, "theme": "light", "background_blur": 30}), encoding="utf-8")
            s = S.load(path)
        self.assertEqual((s.theme, s.background_blur, s.accent, s.font), ("light", 30, "#34d9c8", "inter"))

    def test_core_does_not_need_the_gui_for_colours(self):
        self.assertEqual(S.normalize_hex("#ABC"), "#aabbcc")


class PresetTest(unittest.TestCase):
    def test_the_four_presets_of_the_design(self):
        self.assertEqual([p.label for p in appearance.PRESETS], ["Miku", "Sakura", "Midnight", "Paper"])
        self.assertEqual(appearance.PRESET_KEYS, ("miku", "sakura", "midnight", "paper"))

    def test_the_default_look_is_miku(self):
        self.assertEqual(appearance.matching_preset(S.Settings()), "miku")

    def test_applying_each_preset_gives_exactly_that_preset(self):
        for key in appearance.PRESET_KEYS:
            changes = appearance.preset_changes(key)
            s = S.Settings()
            for name, value in changes.items():
                setattr(s, name, S.Settings.coerce(name, value))
            self.assertEqual(appearance.matching_preset(s), key)

    def test_a_preset_only_writes_mode_accent_and_glows(self):
        for key in appearance.PRESET_KEYS:
            self.assertEqual(set(appearance.preset_changes(key)), {"theme", "accent", "background_glows"})

    def test_one_changed_value_makes_the_look_custom(self):
        s = S.Settings(**appearance.preset_changes("sakura"))
        self.assertEqual(appearance.matching_preset(s), "sakura")
        s.accent = "#123456"
        self.assertIsNone(appearance.matching_preset(s))
        s = S.Settings(**appearance.preset_changes("midnight"))
        s.theme = "system"
        self.assertIsNone(appearance.matching_preset(s))

    def test_the_things_a_preset_leaves_alone_do_not_decide_the_match(self):
        s = S.Settings(**appearance.preset_changes("paper"), panel_opacity=0.4, background_blur=3, font="rounded", font_size=17)
        self.assertEqual(appearance.matching_preset(s), "paper")

    def test_preset_accents_are_swatches_of_the_design(self):
        swatches = {v.lower() for v in tokens.ACCENTS.values()}
        for p in appearance.PRESETS:
            self.assertIn(p.accent.lower(), swatches, p.key)
            self.assertIn(p.mode, tokens.MODES)

    def test_every_preset_keeps_the_contrast_promises_in_its_mode(self):
        for p in appearance.PRESETS:
            theme = tokens.build_theme(tokens.ThemeSpec(mode=p.mode, accent=p.accent))
            for what, ratio, need in tokens.contrast_table(theme):
                self.assertGreaterEqual(ratio, need, f"{p.key}: {what}")
            self.assertEqual(lint.lint(engine.stylesheet(theme)), [])

    def test_unknown_preset_is_a_key_error(self):
        with self.assertRaises(KeyError):
            appearance.preset("neon")

    def test_reset_covers_everything_the_screen_edits_and_gives_the_shipped_look(self):
        changes = appearance.reset_changes()
        self.assertEqual(set(changes), set(appearance.APPEARANCE_KEYS))
        s = S.Settings(theme="light", accent="#123456", panel_opacity=0.9, font="rounded", font_size=18, background_image="x.png",
                       background_blur=2, background_dim=0.7, background_glows="#fff,#000,#123", auto_dark_from=22)
        for name, value in changes.items():
            setattr(s, name, S.Settings.coerce(name, value))
        self.assertEqual(s.to_dict(), S.Settings().to_dict())
        self.assertEqual(appearance.matching_preset(s), "miku")

    def test_the_keys_that_restyle_the_application_are_a_subset_of_the_screens(self):
        self.assertTrue(appearance.THEME_KEYS < appearance.APPEARANCE_KEYS)
        for key in appearance.APPEARANCE_KEYS:
            self.assertIn(key, S.Settings.names())


class SettingsToThemeTest(unittest.TestCase):
    def test_defaults_give_the_default_spec(self):
        spec = appearance.spec_from_settings(S.Settings(), "dark").normalized()
        self.assertEqual((spec.mode, spec.accent, spec.panel_opacity, spec.font_px), ("dark", "#34d9c8", None, 14))

    def test_every_setting_reaches_the_spec(self):
        s = S.Settings(accent="#ff78aa", panel_opacity=0.4, font="rounded", font_size=17)
        spec = appearance.spec_from_settings(s, "light").normalized()
        self.assertEqual((spec.mode, spec.accent, spec.panel_opacity, spec.font_px), ("light", "#ff78aa", 0.4, 17))
        self.assertIn("Nunito", spec.font_body)
        self.assertEqual(spec.font_heading[0], "Nunito")

    def test_the_theme_shows_the_choice(self):
        base = tokens.build_theme(appearance.spec_from_settings(S.Settings(), "dark"))
        other = tokens.build_theme(appearance.spec_from_settings(S.Settings(accent="#ff78aa", panel_opacity=0.9, font_size=18), "dark"))
        self.assertNotEqual(base.variables["accent"], other.variables["accent"])
        self.assertEqual(other.colors["panel"].a, 0.9)
        self.assertEqual(other.variables["font_px"], "18")
        self.assertEqual(int(other.variables["font_px_h1"]), round(18 * 1.6))

    def test_an_unknown_font_name_means_the_default(self):
        self.assertEqual(appearance.font_stacks("nonsense"), appearance.font_stacks("inter"))

    def test_every_font_choice_exists_in_the_settings_and_the_other_way_round(self):
        self.assertEqual(set(tokens.FONT_CHOICES), set(S.CHOICES["font"]))
        self.assertEqual(set(tokens.FONT_OWN), set(tokens.FONT_CHOICES))

    def test_every_font_stack_ends_in_japanese_fall_backs(self):
        for key, (_label, body, _heading) in tokens.FONT_CHOICES.items():
            self.assertTrue({"Yu Gothic UI", "Noto Sans JP"} & set(body), key)

    def test_a_font_is_available_when_one_of_its_families_is_installed(self):
        self.assertTrue(tokens.font_available("inter", ["inter", "Arial"]))
        self.assertFalse(tokens.font_available("inter", ["Arial"]))
        self.assertTrue(tokens.font_available("rounded", ["Varela Round"]))
        self.assertTrue(tokens.font_available("inter", None))

    def test_the_heading_font_rule_uses_an_installed_family_only(self):
        spec = appearance.spec_from_settings(S.Settings(font="rounded"), "dark")
        self.assertIn('font-family: "Nunito";', engine.stylesheet(tokens.build_theme(spec, installed_fonts=["Nunito"])))
        self.assertNotIn("font-family", engine.stylesheet(tokens.build_theme(spec, installed_fonts=["Arial"])))

    def test_default_opacity_is_the_modes_own(self):
        self.assertEqual((tokens.default_opacity("dark"), tokens.default_opacity("light")), (0.58, 0.60))
        self.assertEqual(tokens.default_opacity("neon"), 0.58)


class AutoModeTest(unittest.TestCase):
    def test_light_by_day_dark_in_the_evening(self):
        for hour, want in ((0, "dark"), (6.99, "dark"), (7, "light"), (12.5, "light"), (18.99, "light"), (19, "dark"), (23.5, "dark")):
            self.assertEqual(appearance.auto_mode(hour, 7, 19), want, hour)

    def test_an_overnight_light_window_works_the_same_way_round(self):
        for hour, want in ((23, "light"), (3, "light"), (6, "dark"), (12, "dark"), (20, "light")):
            self.assertEqual(appearance.auto_mode(hour, 20, 6), want, hour)

    def test_equal_hours_mean_always_dark(self):
        self.assertEqual({appearance.auto_mode(h, 9, 9) for h in range(24)}, {"dark"})
        self.assertIsNone(appearance.next_switch(dt.datetime(2026, 12, 20, 12), 9, 9))
        self.assertIsNone(appearance.seconds_until_switch(dt.datetime(2026, 12, 20, 12), 9, 9))

    def test_the_clock_with_minutes(self):
        self.assertEqual(appearance.mode_at(dt.datetime(2026, 12, 20, 18, 59), 7, 19), "light")
        self.assertEqual(appearance.mode_at(dt.datetime(2026, 12, 20, 19, 0), 7, 19), "dark")

    def test_the_next_switch_is_the_next_hour_on_the_dot(self):
        self.assertEqual(appearance.next_switch(dt.datetime(2026, 12, 20, 18, 30), 7, 19), dt.datetime(2026, 12, 20, 19))
        self.assertEqual(appearance.next_switch(dt.datetime(2026, 12, 20, 19, 0), 7, 19), dt.datetime(2026, 12, 21, 7))
        self.assertEqual(appearance.next_switch(dt.datetime(2026, 12, 20, 2, 0), 7, 19), dt.datetime(2026, 12, 20, 7))
        self.assertEqual(appearance.next_switch(dt.datetime(2026, 12, 20, 23, 59, 59), 7, 19), dt.datetime(2026, 12, 21, 7))

    def test_seconds_until_the_switch(self):
        self.assertEqual(appearance.seconds_until_switch(dt.datetime(2026, 12, 20, 18, 30), 7, 19), 1800.0)
        self.assertEqual(appearance.seconds_until_switch(dt.datetime(2026, 12, 20, 18, 59, 59, 800000), 7, 19), 1.0)

    def test_the_mode_after_the_switch_is_the_other_one(self):
        for light_from, dark_from in ((7, 19), (20, 6), (0, 12), (5, 23)):
            now = dt.datetime(2026, 12, 20, 13, 17)
            when = appearance.next_switch(now, light_from, dark_from)
            self.assertNotEqual(appearance.mode_at(now, light_from, dark_from), appearance.mode_at(when, light_from, dark_from))
            self.assertEqual(appearance.mode_at(when - dt.timedelta(seconds=1), light_from, dark_from), appearance.mode_at(now, light_from, dark_from))


class GlowsInTheBackgroundTest(unittest.TestCase):
    GLOWS = ("#ff78aa", "#ffb3cf", "#c9a7ff")

    def test_glows_are_cleaned_or_dropped(self):
        self.assertEqual(bg.BackgroundSpec(glows=("#FFF", "#000", "123456")).normalized().glows, ("#ffffff", "#000000", "#123456"))
        for bad in ((), ("#fff",), ("#fff", "#000"), ("#fff", "nope", "#000"), None):
            self.assertEqual(bg.BackgroundSpec(glows=bad).normalized().glows, (), bad)

    def test_the_designs_own_colours_are_unchanged(self):
        for mode in bg._WINDOW:
            a, b = bg.render_gradient(mode, (320, 200)), bg.render_gradient(mode, (320, 200), ())
            self.assertEqual(a.tobytes(), b.tobytes())

    def test_other_glows_make_another_picture(self):
        a, b = bg.render_gradient("dark", (320, 200)), bg.render_gradient("dark", (320, 200), self.GLOWS)
        self.assertNotEqual(a.tobytes(), b.tobytes())
        self.assertEqual(a.size, b.size)

    def test_a_glow_colour_really_is_where_the_glow_is(self):
        img = bg.render_gradient("dark", (600, 380), ("#ff0000", "#00ff00", "#0000ff"))
        r, g, b = img.getpixel((72, 68))
        self.assertGreater(r, g + 20)
        self.assertGreater(r, b + 20)

    def test_cache_keys_know_the_glows_but_pictures_ignore_them(self):
        size = (320, 320)
        plain = bg.cache_key(bg.BackgroundSpec("dark"), size)
        self.assertNotEqual(plain, bg.cache_key(bg.BackgroundSpec("dark", glows=self.GLOWS), size))
        self.assertEqual(bg.cache_key(bg.BackgroundSpec("dark", glows=()), size), plain)
        with tempfile.TemporaryDirectory() as tmp:
            photo = Path(tmp) / "p.png"
            two_colour_cover(photo)
            a = bg.cache_key(bg.BackgroundSpec("dark", str(photo)), size)
            b = bg.cache_key(bg.BackgroundSpec("dark", str(photo), glows=self.GLOWS), size)
            self.assertEqual(a, b)

    def test_the_cache_makes_a_file_with_the_glows(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = bg.BackgroundCache(tmp)
            plain = cache.ensure(bg.BackgroundSpec("dark"), (1200, 760))
            tinted = cache.ensure(bg.BackgroundSpec("dark", glows=self.GLOWS), (1200, 760))
            self.assertNotEqual(plain, tinted)
            self.assertTrue(plain.exists() and tinted.exists())

    def test_check_picture(self):
        with tempfile.TemporaryDirectory() as tmp:
            good, bad, tiny = Path(tmp) / "g.png", Path(tmp) / "b.png", Path(tmp) / "t.png"
            two_colour_cover(good)
            bad.write_bytes(b"this is not a picture")
            Image.new("RGB", (1, 1)).save(tiny)
            self.assertIsNone(bg.check_picture(good))
            self.assertIn("cannot be used", bg.check_picture(bad))
            self.assertIn("does not exist", bg.check_picture(Path(tmp) / "nothing.png"))
            self.assertIn("too small", bg.check_picture(tiny))


class AlbumColorTest(unittest.TestCase):
    def test_the_two_real_colours_come_first_and_black_and_white_are_left_out(self):
        colors = albumcolor.dominant_colors(two_colour_cover())
        self.assertEqual(len(colors), 2)
        self.assertEqual(colors[0], "#e62850")
        self.assertEqual(colors[1], "#2878e6")

    def test_greys_give_nothing(self):
        self.assertEqual(albumcolor.dominant_colors(Image.new("RGB", (50, 50), (128, 128, 128))), [])
        self.assertEqual(albumcolor.accent_candidates(Image.new("RGB", (50, 50), (250, 250, 250))), [])

    def test_a_file_path_works_like_an_image_and_count_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cover.png"
            two_colour_cover(path)
            self.assertEqual(albumcolor.dominant_colors(path), albumcolor.dominant_colors(two_colour_cover()))
            self.assertEqual(len(albumcolor.dominant_colors(path, 1)), 1)

    def test_a_missing_or_damaged_file_raises_what_the_callers_catch(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "x.png"
            bad.write_bytes(b"nope")
            for path in (bad, Path(tmp) / "missing.png"):
                with self.assertRaises((OSError, ValueError)):
                    albumcolor.dominant_colors(path)

    def test_colours_that_look_alike_count_once(self):
        img = Image.new("RGB", (100, 100), (230, 40, 80))
        ImageDraw.Draw(img).rectangle([0, 0, 99, 49], fill=(236, 46, 84))
        self.assertEqual(len(albumcolor.dominant_colors(img, 4)), 1)

    def test_accent_candidates_are_vivid_and_neither_dark_nor_pale(self):
        import colorsys

        pale = Image.new("RGB", (60, 60), (200, 150, 160))
        dark = Image.new("RGB", (60, 60), (60, 10, 20))
        for img in (pale, dark, two_colour_cover()):
            for hexcolor in albumcolor.accent_candidates(img):
                r, g, b = (int(hexcolor[i:i + 2], 16) / 255 for i in (1, 3, 5))
                _h, lightness, saturation = colorsys.rgb_to_hls(r, g, b)
                self.assertGreaterEqual(lightness, 0.40, hexcolor)
                self.assertLessEqual(lightness, 0.70, hexcolor)
                self.assertGreaterEqual(saturation, 0.53, hexcolor)

    def test_the_theme_can_use_every_candidate_as_an_accent(self):
        for hexcolor in albumcolor.accent_candidates(two_colour_cover()):
            for mode in tokens.MODES:
                theme = tokens.build_theme(tokens.ThemeSpec(mode=mode, accent=hexcolor))
                for what, ratio, need in tokens.contrast_table(theme):
                    self.assertGreaterEqual(ratio, need, f"{mode} {hexcolor}: {what}")


class PaletteCacheTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_put_get_and_persist(self):
        cache = albumcolor.PaletteCache(self.dir / "p.json")
        self.assertIsNone(cache.get("album:1"))
        cache.put("album:1", ["#e62850", "#2878e6"])
        self.assertEqual(cache.get("album:1"), ["#e62850", "#2878e6"])
        self.assertEqual(albumcolor.PaletteCache(self.dir / "p.json").get("album:1"), ["#e62850", "#2878e6"])

    def test_a_damaged_cache_file_is_an_empty_cache(self):
        path = self.dir / "p.json"
        for text in ("not json", "[1, 2]", '{"a": 5}', ""):
            path.write_text(text, encoding="utf-8")
            cache = albumcolor.PaletteCache(path)
            self.assertIsNone(cache.get("a"), text)
            cache.put("b", ["#112233"])
            self.assertEqual(albumcolor.PaletteCache(path).get("b"), ["#112233"])

    def test_the_oldest_entries_go_first(self):
        with mock.patch.object(albumcolor, "CACHE_ENTRIES", 3):
            cache = albumcolor.PaletteCache(self.dir / "p.json")
            for i in range(5):
                cache.put(f"k{i}", ["#112233"])
            cache.put("k2", ["#445566"])
            cache.put("k5", ["#778899"])
            self.assertEqual([k for k in ("k0", "k1", "k2", "k3", "k4", "k5") if cache.get(k) is not None], ["k2", "k4", "k5"])

    def test_a_picture_is_analysed_once(self):
        picture = self.dir / "cover.png"
        two_colour_cover(picture)
        cache = albumcolor.PaletteCache(self.dir / "p.json")
        real = albumcolor.accent_candidates
        with mock.patch.object(albumcolor, "accent_candidates", side_effect=real) as spy:
            first = cache.accents_for(picture)
            second = cache.accents_for(picture)
        self.assertEqual(first, second)
        self.assertEqual(spy.call_count, 1)

    def test_a_changed_file_is_analysed_again(self):
        picture = self.dir / "cover.png"
        two_colour_cover(picture)
        key = albumcolor.file_key(picture)
        Image.new("RGB", (80, 80), (40, 200, 90)).save(picture)
        self.assertNotEqual(albumcolor.file_key(picture), key)
        self.assertEqual(albumcolor.PaletteCache(self.dir / "p.json").accents_for(picture)[0][1:3], "28")

    def test_the_caller_can_choose_the_key_an_album_for_example(self):
        picture = self.dir / "cover.png"
        two_colour_cover(picture)
        cache = albumcolor.PaletteCache(self.dir / "p.json")
        cache.accents_for(picture, key="album:42")
        self.assertIsNotNone(cache.get("album:42"))
        self.assertIsNone(cache.get(albumcolor.file_key(picture)))

    def test_an_unreadable_picture_gives_nothing_and_is_not_cached(self):
        cache = albumcolor.PaletteCache(self.dir / "p.json")
        self.assertEqual(cache.accents_for(self.dir / "missing.png"), [])
        self.assertFalse((self.dir / "p.json").exists())

    def test_it_can_be_used_from_several_threads(self):
        cache = albumcolor.PaletteCache(self.dir / "p.json")
        errors = []

        def work(n):
            try:
                for i in range(20):
                    cache.put(f"t{n}-{i}", ["#112233"])
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=work, args=(n,)) for n in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(json.loads((self.dir / "p.json").read_text(encoding="utf-8"))), 80)

    def test_the_palette_file_lives_in_the_data_folder(self):
        with mock.patch.dict("os.environ", {"UTABAKO_HOME": str(self.dir)}):
            self.assertEqual(paths.palettes_path(), self.dir / "palettes.json")


class StyleSheetPartsTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.template = engine.load_template()

    def test_the_template_has_chips_presets_sliders_and_titles(self):
        for part in ('QPushButton[chip="true"]', 'QPushButton[chip="true"]:checked', 'QToolButton[preset="true"]', 'QToolButton[preset="true"]:checked',
                     "QSlider::groove:horizontal",
                     "QSlider::handle:horizontal", "QSlider::sub-page:horizontal", "QLabel#sectionTitle", "QLabel#groupTitle"):
            self.assertIn(part, self.template)

    def test_every_look_still_renders_clean_with_the_new_parts(self):
        for mode in tokens.MODES:
            for density in tokens.DENSITIES:
                for font in tokens.FONT_CHOICES:
                    body, heading = appearance.font_stacks(font)
                    spec = tokens.ThemeSpec(mode=mode, density=density, font_body=body, font_heading=heading, font_px=17)
                    sheet = engine.stylesheet(tokens.build_theme(spec, installed_fonts=list(body) + list(heading)))
                    self.assertEqual(lint.lint(sheet), [], f"{mode} {density} {font}")

    def test_the_linter_knows_sliders_and_still_refuses_misspellings(self):
        self.assertEqual(lint.lint("QSlider::groove:horizontal { background: #112233; height: 6px; border-radius: 3px; }"), [])
        self.assertEqual(lint.lint("QSlider::handle:horizontal { margin: -6px 0; width: 14px; }"), [])
        self.assertTrue(lint.lint("QSlider::grove:horizontal { height: 6px; }"))
        self.assertTrue(lint.lint("QSliders { height: 6px; }"))

    def test_chips_are_pills_and_follow_the_density(self):
        comfortable = tokens.build_theme(tokens.ThemeSpec(density="comfortable")).variables
        compact = tokens.build_theme(tokens.ThemeSpec(density="compact")).variables
        self.assertEqual((comfortable["h_chip"], comfortable["radius_chip"], comfortable["h_preset"]), ("30", "16", "62"))
        self.assertEqual((compact["h_chip"], compact["radius_chip"], compact["h_preset"]), ("24", "13", "48"))
        self.assertLess(int(compact["h_chip"]), int(comfortable["h_chip"]))

    def test_the_text_on_a_checked_chip_reads(self):
        for mode in tokens.MODES:
            for accent in tokens.ACCENTS.values():
                theme = tokens.build_theme(tokens.ThemeSpec(mode=mode, accent=accent))
                rows = {what: (ratio, need) for what, ratio, need in tokens.contrast_table(theme)}
                ratio, need = rows["text on accent button"]
                self.assertGreaterEqual(ratio, need, f"{mode} {accent}")


class ThemeCommandTest(TempHome):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_check_covers_the_presets_and_the_fonts_too(self):
        code, out, _ = self.run_cli("theme", "check")
        self.assertEqual(code, 0, out)
        for label in ("Miku", "Sakura", "Midnight", "Paper", "Inter", "Space Grotesk", "Noto Sans JP", "Rounded"):
            self.assertIn(label, out)
        self.assertNotIn("FAIL", out)
        self.assertEqual(out.count("[ OK ]"), 2 * (len(tokens.ACCENTS) + len(tokens.DENSITIES)) + len(appearance.PRESETS) + len(tokens.FONT_CHOICES))

    def test_render_with_a_preset_and_a_font(self):
        code, out, err = self.run_cli("theme", "render", "--preset", "paper", "--font", "rounded", "--font-size", "16", "--fonts", "Nunito")
        self.assertEqual(code, 0, err)
        self.assertIn("#e9f2f6", out)
        self.assertIn('font-family: "Nunito";', out)
        self.assertIn("font-size: 16px", out)
        self.assertEqual(lint.lint(out), [])

    def test_background_with_a_preset_or_glows(self):
        plain, tinted, custom = (Path(self.home) / n for n in ("a.png", "b.png", "c.png"))
        self.assertEqual(self.run_cli("theme", "background", "--out", str(plain))[0], 0)
        code, out, _ = self.run_cli("theme", "background", "--preset", "midnight", "--out", str(tinted))
        self.assertEqual(code, 0)
        self.assertNotEqual(Image.open(plain).tobytes(), Image.open(tinted).tobytes())
        self.assertEqual(self.run_cli("theme", "background", "--glows", "#ff0000", "#00ff00", "#0000ff", "--out", str(custom))[0], 0)
        self.assertNotEqual(Image.open(custom).tobytes(), Image.open(tinted).tobytes())

    def test_a_bad_glow_colour_is_said(self):
        code, _out, err = self.run_cli("theme", "background", "--glows", "#ff0000", "nope", "#0000ff")
        self.assertEqual(code, 2)
        self.assertIn("--glows", err)

    def test_palette_prints_the_colours_of_a_picture(self):
        path = Path(self.home) / "cover.png"
        two_colour_cover(path)
        code, out, _ = self.run_cli("theme", "palette", "--image", str(path))
        self.assertEqual(code, 0)
        self.assertIn("#e62850", out)
        self.assertIn("#2878e6", out)

    def test_palette_needs_a_readable_picture(self):
        self.assertEqual(self.run_cli("theme", "palette")[0], 2)
        code, _out, err = self.run_cli("theme", "palette", "--image", str(Path(self.home) / "none.png"))
        self.assertEqual(code, 1)
        self.assertIn("cannot read", err)

    def test_settings_set_accepts_and_refuses_the_new_settings(self):
        self.assertEqual(self.run_cli("settings", "set", "accent", "FF78AA")[0], 0)
        self.assertEqual(json.loads(self.run_cli("settings", "show")[1])["accent"], "#ff78aa")
        self.assertEqual(self.run_cli("settings", "set", "theme", "auto")[0], 0)
        code, _out, err = self.run_cli("settings", "set", "panel_opacity", "0.1")
        self.assertNotEqual(code, 0)
        self.assertIn("panel_opacity", err)


if __name__ == "__main__":
    unittest.main()
