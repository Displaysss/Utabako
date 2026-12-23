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


    def test_artist_and_song_modes_filter_by_their_field(self):
        class Backend:
            def search(self, query, filter=None, limit=10):
                return [{"videoId": "a", "title": "Idol", "artists": [{"name": "YOASOBI"}]},
                        {"videoId": "b", "title": "Yoasobi Night", "artists": [{"name": "Someone"}]}]

        self.assertEqual([(r.video_id, r.more) for r in sl.run_search("yoasobi", Backend(), "artist")], [("a", False), ("b", True)])
        self.assertEqual([(r.video_id, r.more) for r in sl.run_search("yoasobi", Backend(), "song")], [("b", False), ("a", True)])
        weak = sl.run_search("nothing", Backend(), "artist")
        self.assertTrue(len(weak) == 2 and all(r.weak for r in weak))

    def test_album_mode_lists_the_tracks(self):
        class Backend:
            def search(self, query, filter=None, limit=10):
                return [{"browseId": "x", "title": "The Book"}]

            def get_album(self, browse_id):
                return {"title": "The Book", "artists": [{"name": "YOASOBI"}],
                        "tracks": [{"videoId": "t1", "title": "Epilogue", "duration_seconds": 60}, {"videoId": None, "title": "gone"}]}

        rows = sl.run_search("the book", Backend(), "album")
        self.assertEqual([(r.video_id, r.artist, r.detail) for r in rows], [("t1", "YOASOBI", "The Book · 1:00")])
