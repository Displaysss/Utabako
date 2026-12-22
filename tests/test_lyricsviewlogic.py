import unittest

from app.gui.lyricsviewlogic import build, current_index


class LyricsViewTests(unittest.TestCase):
    def test_split_and_position(self):
        lines = build("[00:01.00]千本桜\n[00:01.00]senbonzakura\n[00:01.00]A thousand cherry trees\n[00:03.00]夜\n[00:03.00]The night")
        self.assertEqual((lines[0].romaji, lines[0].translation), ("senbonzakura", "A thousand cherry trees"))
        self.assertEqual((lines[1].romaji, lines[1].translation), ("", "The night"))
        self.assertEqual([current_index(lines, ms) for ms in (0, 1500, 9000)], [-1, 0, 1])
        self.assertEqual(current_index(build("a\nb"), 100), -1)
        self.assertEqual(build("", [("x", 2000)])[0].ms, 2000)
