import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.gui.lyricsviewlogic import Line
from app.gui.minilogic import PRESETS, blend, lyric_for

try:
    from PySide6.QtWidgets import QApplication
    HAVE_QT = True
except ImportError:
    HAVE_QT = False


class MiniLogicTest(unittest.TestCase):
    def test_blend_reaches_both_ends(self):
        self.assertEqual(blend(PRESETS[0], PRESETS[2], 0.0)["window"], PRESETS[0]["window"])
        self.assertEqual(blend(PRESETS[0], PRESETS[2], 1.0)["window"], PRESETS[2]["window"])

    def test_lyric_follows_position(self):
        lines = [Line(1000, "a"), Line(2000, "b", "r", "t")]
        self.assertEqual(lyric_for(lines, 0), ("a", "", ""))
        self.assertEqual(lyric_for(lines, 2500), ("b", "r", "t"))
        self.assertEqual(lyric_for([], 0)[0], "No lyrics for this song")


@unittest.skipUnless(HAVE_QT, "PySide6 is not installed")
class MiniPlayerTest(unittest.TestCase):
    def test_size_button_cycles_the_three_sizes(self):
        from app.gui.mini import MiniPlayer
        from app.gui.player import PlayerBar

        self.app = QApplication.instance() or QApplication([])
        mini = MiniPlayer(PlayerBar(lambda *_: None), motion_enabled=lambda: False)
        seen = []
        for _ in range(3):
            mini.size_button.click()
            seen.append((mini.width(), mini.height()))
        self.assertEqual(seen, [(380, 580), (500, 148), (340, 400)])


if __name__ == "__main__":
    unittest.main()
