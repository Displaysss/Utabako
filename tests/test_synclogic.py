import unittest

from app.gui.lyricsviewlogic import build
from app.gui.synclogic import TapSync


class TapSyncTests(unittest.TestCase):
    def test_plain_pairs_stamp_and_undo(self):
        s = TapSync(build("夜\nyoru\n\n朝\nasa"))
        self.assertEqual((len(s.lines), s.mode()), (2, "jp_romaji"))
        self.assertTrue(s.stamp(1000))
        self.assertFalse(s.stamp(900))
        self.assertEqual(s.undo(), 0)
        s.stamp(1000)
        s.stamp(2500)
        self.assertTrue(s.complete)
        self.assertEqual([(x.t, x.romaji) for x in s.document().lines], [(1.0, "yoru"), (2.5, "asa")])

class TimelineTests(unittest.TestCase):
    def test_existing_times_move_and_shift(self):
        s = TapSync(build("[00:01.00]a\n[00:02.00]b"))
        self.assertEqual(s.times, [1000, 2000])
        s.move(0, 5000)
        self.assertEqual(s.times[0], 1990)
        s.shift(-5000)
        self.assertEqual(s.times, [0, 10])

class ImportTests(unittest.TestCase):
    def test_load_and_export_round_trip(self):
        s = TapSync([])
        self.assertFalse(s.load(""))
        self.assertTrue(s.load("[00:01.00]夜\n[00:01.00]yoru"))
        other = TapSync([])
        other.load(s.lrc())
        self.assertEqual((other.times, other.lines[0].romaji), ([1000], "yoru"))
