import unittest

from app.core import bulk
from app.core.tagger.common import TagBundle


class BulkTests(unittest.TestCase):
    def test_preview_merges_guests_and_blank_keeps(self):
        items = [("a.mp3", TagBundle(title="A", artist="TAK")), ("b.mp3", TagBundle(title="B", artist="TAK, DORIDORI"))]
        self.assertEqual(len(bulk.preview(items, {"album": "X"})), 2)
        groups = bulk.preview(items, {"album": "X", "album_artist": "TAK", "artist": "  "})
        self.assertEqual(groups, [("X", "TAK", ["A", "B"])])
