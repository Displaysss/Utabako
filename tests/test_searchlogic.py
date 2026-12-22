import unittest
from types import SimpleNamespace as NS

from app.gui import searchlogic as sl


def hit(vid, accepted=True):
    meta = NS(video_id=vid, title="T", artist_line="A", album=None, duration=65)
    return NS(meta=meta, accepted=accepted, badge="Topic")


class SearchLogicTest(unittest.TestCase):
    def test_links_are_not_searched(self):
        self.assertTrue(sl.is_search("yoasobi idol"))
        self.assertFalse(sl.is_search("https://youtu.be/dQw4w9WgXcQ"))

    def test_best_first_and_rejected_hidden(self):
        b = hit("b")
        rows = sl.rows_from(NS(hits=[hit("a"), b, hit("c", False), hit("a")], chosen=b))
        self.assertEqual([r.video_id for r in rows], ["b", "a"])
        self.assertTrue(rows[0].best)
        self.assertEqual(rows[0].detail, "1:05")

    def test_weak_results_are_marked(self):
        self.assertTrue(sl.rows_from(NS(hits=[hit("c", False)], chosen=None))[0].weak)
