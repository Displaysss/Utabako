import unittest

from app.gui.playerlogic import PlayList


class PlayListTests(unittest.TestCase):
    def test_steps_and_back(self):
        p = PlayList(["a", "b"], 0)
        self.assertFalse(p.step(-1))
        self.assertTrue(p.step(1))
        p.back(10_000)
        self.assertEqual(p.current, "b")
        p.back(100)
        self.assertEqual(p.current, "a")
        self.assertIsNone(PlayList().current)
