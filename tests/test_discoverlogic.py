import unittest

from app.gui import discoverlogic as d


class MixTest(unittest.TestCase):
    def test_shared_songs_first_and_owned_left_out(self):
        t = lambda v: {"videoId": v, "title": v, "artists": [{"name": "A"}]}
        rows = d.mix({"own"}, [[t("own"), t("a"), t("b")], [t("b")]])
        self.assertEqual([r["video_id"] for r in rows], ["b", "a"])

    def test_charts_and_songs(self):
        class Fake:
            def get_charts(self, country):
                return {"videos": [{"title": "Top", "playlistId": "PL1"}], "artists": []}

            def get_playlist(self, pid, limit=None):
                return {"tracks": [{"videoId": "a", "title": "S", "artists": [{"name": "A"}]}, {"videoId": None}]}
        self.assertEqual(d.browse("charts", "ZZ", Fake())[0]["value"], "PL1")
        self.assertEqual([r["value"] for r in d.browse("playlist", "PL1", Fake())], ["a"])
