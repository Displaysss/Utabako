import unittest
from types import SimpleNamespace as NS

from app.core import tag_edits
from app.gui import previewlogic as pl


class PreviewTest(unittest.TestCase):
    def test_only_changes_are_sent(self):
        before = {"title": "A", "artists": "X", "album": "", "year": ""}
        self.assertEqual(pl.edits(before, dict(before, artists="X, Y")), {"artists": ["X", "Y"]})
        with self.assertRaises(ValueError):
            pl.edits(before, dict(before, year="20"))

    def test_new_album_drops_old_numbers(self):
        meta = NS(title="A", artists=["X"], album_artist="X", year=None, album="Old", track_no=3, track_total=9,
                  album_id="id", album_type="Album")
        tag_edits.apply(meta, {"album": "New"})
        self.assertEqual((meta.album, meta.track_no, meta.album_id), ("New", None, None))

    def test_albums_are_merged_and_compilations_go_last(self):
        def c(name, year, kind="album", no=None):
            return NS(name=name, year=year, kind=kind, track_no=no, track_total=None, lists_song=True)
        got = pl.album_options([c("Best", 2001, "compilation"), c("Song", 2012), c("Song - Single", 2010, no=1)])
        self.assertEqual([(o["name"], o["year"], o["track_no"]) for o in got], [("Song", "2010", 1), ("Best", "2001", None)])

    def test_crop_is_a_square_inside_the_picture(self):
        from app.core.picture_edits import crop_box
        self.assertEqual(crop_box(400, 200, 1, 0.5, 0.5), (100, 0, 300, 200))
        self.assertEqual(crop_box(400, 200, 2, 1, 1), (300, 100, 400, 200))
