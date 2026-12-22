import unittest

try:
    from app.gui.thumbs import video_id
except ImportError:
    video_id = None


@unittest.skipIf(video_id is None, "PySide6 is not installed")
class ThumbTests(unittest.TestCase):
    def test_video_id(self):
        self.assertEqual(video_id("https://music.youtube.com/watch?v=abcdefghijk"), "abcdefghijk")
        self.assertEqual(video_id("abcdefghijk"), "abcdefghijk")
        self.assertIsNone(video_id("Senbonzakura by Miku"))
