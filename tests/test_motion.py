import sys
import unittest
from unittest import mock

from app.core import settings as S
from app.gui import motion
from app.gui.theme import appearance


class ResolveTest(unittest.TestCase):
    def test_on_and_off_are_absolute(self):
        for system in (True, False):
            self.assertTrue(motion.resolve("on", system))
            self.assertFalse(motion.resolve("off", system))

    def test_system_follows_windows(self):
        self.assertTrue(motion.resolve("system", True))
        self.assertFalse(motion.resolve("system", False))

    def test_an_unknown_value_follows_the_system_too(self):
        self.assertFalse(motion.resolve("???", False))
        self.assertTrue(motion.resolve("???", True))


class EnabledTest(unittest.TestCase):
    def test_on_and_off_never_ask_the_system(self):
        with mock.patch.object(motion, "system_allows_animation", side_effect=AssertionError("asked")):
            self.assertTrue(motion.enabled("on"))
            self.assertFalse(motion.enabled("off"))

    def test_system_asks_the_system(self):
        with mock.patch.object(motion, "system_allows_animation", return_value=False):
            self.assertFalse(motion.enabled("system"))
        with mock.patch.object(motion, "system_allows_animation", return_value=True):
            self.assertTrue(motion.enabled("system"))

    def test_other_platforms_always_allow(self):
        with mock.patch.object(sys, "platform", "linux"):
            self.assertTrue(motion.system_allows_animation())

    def test_durations_are_short(self):
        for ms in (motion.PAGE_FADE_MS, motion.NAV_SLIDE_MS, motion.HOVER_MS, motion.PROGRESS_MS):
            self.assertTrue(0 < ms <= 300, ms)


class VeilTest(unittest.TestCase):
    def test_strength_at_rest_hover_and_press(self):
        self.assertEqual(motion.veil_alpha(0), 0)
        self.assertEqual(motion.veil_alpha(1), motion.HOVER_ALPHA)
        self.assertEqual(motion.veil_alpha(2), motion.PRESS_ALPHA)

    def test_it_grows_in_a_straight_line_and_is_clamped(self):
        values = [motion.veil_alpha(x / 4) for x in range(9)]
        self.assertEqual(values, sorted(values))
        self.assertEqual(motion.veil_alpha(-3), 0)
        self.assertEqual(motion.veil_alpha(9), motion.PRESS_ALPHA)
        self.assertEqual(motion.veil_alpha(0.5), round(motion.HOVER_ALPHA / 2))

    def test_the_veil_stays_subtle(self):
        self.assertLess(motion.PRESS_ALPHA, 64)

    def test_target_level(self):
        t = motion.target_level
        self.assertEqual(t(enabled=True, hovered=False, pressed=False), 0)
        self.assertEqual(t(enabled=True, hovered=True, pressed=False), 1)
        self.assertEqual(t(enabled=True, hovered=True, pressed=True), 2)
        self.assertEqual(t(enabled=True, hovered=False, pressed=True), 2)
        self.assertEqual(t(enabled=False, hovered=True, pressed=True), 0)


class IdleTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from pathlib import Path

        cls.files = {p: p.read_text(encoding="utf-8") for p in (Path(__file__).resolve().parent.parent / "app" / "gui").rglob("*.py")}

    def test_every_timer_is_a_single_shot(self):
        for path, text in self.files.items():
            made = text.count("QTimer(")
            self.assertLessEqual(made, text.count("setSingleShot(True)"), f"{path.name}: a QTimer that is not a single shot")

    def test_no_free_running_timer_or_busy_indicator(self):
        for path, text in self.files.items():
            self.assertNotIn("startTimer(", text, path.name)
            self.assertNotIn("setRange(0, 0)", text, f"{path.name}: Qt's busy indicator runs a timer for as long as it is shown")


class SettingTest(unittest.TestCase):
    def test_default_follows_windows(self):
        self.assertEqual(S.Settings().animations, "system")

    def test_the_three_choices_are_accepted_and_others_refused(self):
        for value in ("system", "on", "off"):
            self.assertEqual(S.Settings.coerce("animations", value), value)
        with self.assertRaises(S.SettingsError):
            S.Settings.coerce("animations", "sometimes")

    def test_reset_covers_it_but_it_restyles_nothing(self):
        self.assertIn("animations", appearance.APPEARANCE_KEYS)
        self.assertNotIn("animations", appearance.THEME_KEYS)
        self.assertEqual(appearance.reset_changes()["animations"], "system")


if __name__ == "__main__":
    unittest.main()
