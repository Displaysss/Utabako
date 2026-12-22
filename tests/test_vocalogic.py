import unittest

from app.gui import vocalogic as v


class VocaTest(unittest.TestCase):
    def test_original_video_is_preferred_and_name_is_the_fallback(self):
        artists = [{"name": "P", "categories": "Producer"}, {"name": "Miku", "categories": "Vocalist"}]
        pvs = [{"service": "Youtube", "pvType": "Reprint", "url": "r"}, {"service": "Youtube", "pvType": "Original", "url": "o"}]
        got = v.song({"name": "S", "artists": artists, "pvs": pvs})
        self.assertEqual((got["value"], got["detail"]), ("o", "P · Miku"))
        self.assertEqual(v.song({"name": "S", "artists": artists})["value"], "P - S")
