import unittest

from app.core.lyrics.base import TrackQuery
from app.core.lyrics.resolver import is_translation
from app.core.models import LyricLine, LyricsDoc


def doc(*lines):
    return LyricsDoc(lines=[LyricLine(None, t) for t in lines])


class TranslationTest(unittest.TestCase):
    query = TrackQuery(["いますぐ輪廻"], ["NAKISO"])

    def test_english_text_of_a_japanese_song_is_refused(self):
        self.assertTrue(is_translation(doc("Retry now, we can't get together", "Promise me, if you lie"), self.query))

    def test_japanese_and_romaji_are_kept(self):
        self.assertFalse(is_translation(doc("いますぐ輪廻", "Retry now"), self.query))
        self.assertFalse(is_translation(doc("ima sugu rinne", "kimi ga suki da yo"), self.query))

    def test_romaji_with_much_english_is_kept(self):
        self.assertFalse(is_translation(doc("kimi no koto ga suki", "I love you", "you and me"), self.query))

    def test_english_titled_songs_are_not_touched(self):
        self.assertFalse(is_translation(doc("the end of you"), TrackQuery(["Monitoring"], ["x"])))


class SplitTitleTest(unittest.TestCase):
    def test_a_two_language_title_is_searched_by_the_japanese_half_first(self):
        from app.core.lyrics.resolver import split_titles

        self.assertEqual(split_titles(["いますぐ輪廻 - Retry Now"]), ["いますぐ輪廻", "いますぐ輪廻 - Retry Now", "Retry Now"])
        self.assertEqual(split_titles(["Song - Remix"]), ["Song - Remix"])
