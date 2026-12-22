import unittest

from app.core.lyrics import resolver as R
from app.core.lyrics.base import Candidate, Provider, ProviderError, TrackQuery
from app.core.models import LyricLine, LyricsDoc
from app.core import cache as cache_mod
from tests.helpers import TempHome


def L(t, text, romaji=None, tr=None):
    return LyricLine(t, text, romaji, tr)


class Fake(Provider):

    def __init__(self, name, doc, priority=100, title="千本桜", artist="黒うさP", fail=False, extra=None):
        self.name, self.doc, self.priority, self.fail = name, doc, priority, fail
        self.title, self.artist, self.extra = title, artist, extra or {}
        self.queries, self.fetched = [], 0

    def search(self, query):
        self.queries.append(query)
        if self.fail:
            raise ProviderError(f"{self.name}: down")
        if self.doc is None:
            return []
        return [Candidate(self.name, "1", self.title, self.artist, synced=self.doc.synced, extra=dict(self.extra))]

    def fetch(self, candidate):
        self.fetched += 1
        return self.doc


class FakeVocaDb(Fake):

    def __init__(self, doc, **kw):
        super().__init__("vocadb", doc, priority=15, **kw)
        self.extra = {"names": ["千本桜", "Senbonzakura"], "producers": ["黒うさP"], "producer_aliases": ["Kurousa-P", "WhiteFlame"],
                      "vocalists": ["初音ミク"], "lyrics": [{"type": "original", "codes": ["ja"], "value": "x"}]}

    def find_songs(self, query):
        self.queries.append(query)
        return [Candidate("vocadb", "8394", self.title, self.artist, extra=dict(self.extra))]

    def search(self, query):
        raise AssertionError("the resolver must reuse find_songs()")


class FakeReader:
    def convert(self, text):
        return "rom:" + text


TIMED = LyricsDoc([L(1.0, "千本桜"), L(5.0, "夜に紛れ"), L(9.0, "千本桜"), L(12.0, "君の声")], synced=True, source="lrclib", language="ja")
RICH = LyricsDoc([L(None, "千本桜", "senbonzakura", "Thousand cherry trees"), L(None, "夜に紛れ", "yoru ni magire", "Hidden in the night"),
                  L(None, "千本桜", "senbonzakura", "Thousand cherry trees"), L(None, "君の声", "kimi no koe", "Your voice")],
                 synced=False, source="vocawiki", language="ja")


class AlignTest(unittest.TestCase):
    def test_identical_lines_with_repeats(self):
        pairs, cov = R.align_docs(TIMED, RICH)
        self.assertEqual(pairs, {0: 0, 1: 1, 2: 2, 3: 3})
        self.assertEqual(cov, 1.0)

    def test_spacing_punctuation_and_blank_lines_do_not_matter(self):
        a = LyricsDoc([L(1, "Look at me!"), L(2, ""), L(3, "ミクミクミー")])
        b = LyricsDoc([L(None, "look at  me"), L(None, "ミクミクミー！")])
        self.assertEqual(R.align_docs(a, b), ({0: 0, 2: 1}, 1.0))

    def test_slightly_different_line_is_paired_in_order(self):
        a = LyricsDoc([L(1, "a1"), L(2, "君の声が届く"), L(3, "c3")])
        b = LyricsDoc([L(None, "a1"), L(None, "君の声は届く"), L(None, "c3")])
        self.assertEqual(R.align_docs(a, b)[0], {0: 0, 1: 1, 2: 2})

    def test_different_song_has_low_coverage(self):
        other = LyricsDoc([L(None, "totally"), L(None, "different"), L(None, "words")])
        self.assertLess(R.align_docs(TIMED, other)[1], 0.3)

    def test_empty(self):
        self.assertEqual(R.align_docs(LyricsDoc([]), RICH), ({}, 0.0))


class MergeTest(unittest.TestCase):
    def test_romaji_and_translation_land_on_timed_lines(self):
        doc, nr, nt, cov = R.merge_layers(TIMED, RICH)
        self.assertEqual((nr, nt, cov), (4, 4, 1.0))
        self.assertEqual([l.t for l in doc.lines], [1.0, 5.0, 9.0, 12.0])
        self.assertEqual(doc.lines[1].romaji, "yoru ni magire")
        self.assertEqual(doc.lines[3].translation, "Your voice")
        self.assertIsNone(TIMED.lines[1].romaji)

    def test_existing_layers_are_kept(self):
        base = LyricsDoc([L(1, "千本桜", "my romaji")], synced=True)
        doc, nr, _, _ = R.merge_layers(base, RICH)
        self.assertEqual((doc.lines[0].romaji, nr), ("my romaji", 0))

    def test_low_coverage_is_not_merged(self):
        other = LyricsDoc([L(None, "千本桜", "x", "y"), L(None, "other", "x", "y"), L(None, "words", "x", "y")])
        doc, nr, nt, cov = R.merge_layers(TIMED, other)
        self.assertEqual((nr, nt), (0, 0))
        self.assertIs(doc, TIMED)


class ResolverTest(unittest.TestCase):
    def resolver(self, *providers, reader=None, cache=None):
        return R.Resolver(list(providers), reader=reader, cache=cache)

    def test_timing_from_lrclib_layers_from_wiki(self):
        lrclib = Fake("lrclib", TIMED, priority=20, title="千本桜 (Senbonzakura)")
        wiki = Fake("vocawiki", RICH, priority=10)
        res = self.resolver(lrclib, wiki).resolve(TrackQuery.simple("黒うさP", "千本桜"))
        self.assertTrue(res.found)
        self.assertTrue(res.doc.synced)
        self.assertEqual(res.doc.lines[1].romaji, "yoru ni magire")
        self.assertEqual(res.doc.lines[1].t, 5.0)
        self.assertEqual(res.used["timing"], "lrclib")
        self.assertEqual(res.used["romaji"], "vocawiki")
        self.assertEqual(res.doc.source, "lrclib+vocawiki")
        self.assertEqual(res.doc.tags["ti"], "千本桜")

    def test_vocadb_enriches_the_query_for_the_other_providers_and_is_reused(self):
        vocadb = FakeVocaDb(RICH)
        lrclib = Fake("lrclib", TIMED, priority=20)
        res = self.resolver(vocadb, lrclib).resolve(TrackQuery.simple("Kurousa-P", "Senbonzakura"))
        seen = lrclib.queries[0]
        self.assertIn("千本桜", seen.titles)
        self.assertIn("WhiteFlame", seen.artists)
        self.assertEqual(len(vocadb.queries), 1)
        self.assertEqual(res.used["romaji"], "vocadb")
        self.assertTrue(res.doc.synced)

    def test_wiki_romaji_wins_over_vocadb_and_vocadb_fills_gaps(self):
        wiki_doc = LyricsDoc([L(None, "千本桜", "wiki romaji"), L(None, "夜に紛れ"), L(None, "千本桜", "wiki romaji"), L(None, "君の声")], source="vocawiki")
        wiki = Fake("vocawiki", wiki_doc, priority=10)
        vocadb = FakeVocaDb(RICH)
        lrclib = Fake("lrclib", TIMED, priority=20)
        res = self.resolver(wiki, vocadb, lrclib).resolve(TrackQuery.simple("黒うさP", "千本桜"))
        self.assertEqual(res.doc.lines[0].romaji, "wiki romaji")
        self.assertEqual(res.doc.lines[1].romaji, "yoru ni magire")
        self.assertEqual(res.doc.lines[1].translation, "Hidden in the night")

    def test_without_synced_lyrics_the_richest_document_is_the_base(self):
        plain = LyricsDoc([L(None, l.text) for l in TIMED.lines], source="lrclib")
        res = self.resolver(Fake("lrclib", plain, priority=20), Fake("vocawiki", RICH, priority=10)).resolve(TrackQuery.simple("黒うさP", "千本桜"))
        self.assertFalse(res.doc.synced)
        self.assertEqual(res.used["text"], "vocawiki")
        self.assertTrue(any("no timestamps" in s for s in res.steps))

    def test_section_labels_are_removed_and_do_not_spoil_the_match(self):
        labeled = LyricsDoc([L(0.0, "[Verse 1]")] + list(TIMED.lines[:2]) + [L(8.0, "[Chorus]")] + list(TIMED.lines[2:]), synced=True, source="lrclib")
        res = self.resolver(Fake("lrclib", labeled, priority=20), Fake("vocawiki", RICH, priority=10)).resolve(TrackQuery.simple("黒うさP", "千本桜"))
        self.assertEqual([l.text for l in res.doc.lines], ["千本桜", "夜に紛れ", "千本桜", "君の声"])
        self.assertTrue(any("2 section label(s) removed" in s for s in res.steps))
        self.assertEqual(res.doc.lines[3].romaji, "kimi no koe")

    def test_failing_provider_is_skipped(self):
        res = self.resolver(Fake("vocawiki", RICH, priority=10, fail=True), Fake("lrclib", TIMED, priority=20)).resolve(TrackQuery.simple("黒うさP", "千本桜"))
        self.assertTrue(res.found)
        self.assertTrue(any("vocawiki: failed" in s for s in res.steps))

    def test_different_text_is_not_merged(self):
        other = LyricsDoc([L(None, "alpha", "a", "A"), L(None, "beta", "b", "B"), L(None, "gamma", "c", "C")], source="vocawiki")
        res = self.resolver(Fake("vocawiki", other, priority=10), Fake("lrclib", TIMED, priority=20)).resolve(TrackQuery.simple("黒うさP", "千本桜"))
        self.assertFalse(res.doc.has_romaji)
        self.assertTrue(any("not merged" in s for s in res.steps))

    def test_pykakasi_fills_only_what_is_missing(self):
        half = LyricsDoc([L(None, "千本桜", "senbonzakura"), L(None, "夜に紛れ"), L(None, "千本桜", "senbonzakura"), L(None, "君の声")], source="vocawiki")
        res = self.resolver(Fake("vocawiki", half, priority=10), Fake("lrclib", TIMED, priority=20), reader=FakeReader()).resolve(TrackQuery.simple("黒うさP", "千本桜"))
        self.assertEqual(res.doc.lines[0].romaji, "senbonzakura")
        self.assertEqual(res.doc.lines[1].romaji, "rom:夜に紛れ")
        self.assertIn("pykakasi", res.used["romaji"])
        self.assertIsNone(res.doc.lines[1].translation)

    def test_no_reader_is_reported(self):
        res = self.resolver(Fake("lrclib", TIMED, priority=20)).resolve(TrackQuery.simple("黒うさP", "千本桜"))
        self.assertFalse(res.doc.has_romaji)
        self.assertTrue(any("pykakasi is not available" in s for s in res.steps))

    def test_english_song_needs_no_romaji(self):
        eng = LyricsDoc([L(1, "Hello there"), L(2, "General Kenobi")], synced=True, source="lrclib")
        res = self.resolver(Fake("lrclib", eng, title="Hello", artist="Someone"), reader=FakeReader()).resolve(TrackQuery.simple("Someone", "Hello"))
        self.assertTrue(res.found)
        self.assertFalse(res.doc.has_romaji)
        self.assertFalse(any("romaji" in s for s in res.steps))

    def test_nothing_found(self):
        res = self.resolver(Fake("lrclib", None), Fake("vocawiki", None)).resolve(TrackQuery.simple("x", "y"))
        self.assertFalse(res.found)
        self.assertIsNone(res.doc)

    def test_wrong_song_is_not_accepted(self):
        res = self.resolver(Fake("lrclib", TIMED, title="Completely other song", artist="Nobody")).resolve(TrackQuery.simple("黒うさP", "千本桜"))
        self.assertFalse(res.found)


class CacheTest(TempHome):
    def test_second_resolve_comes_from_the_cache(self):
        lrclib = Fake("lrclib", TIMED, priority=20)
        wiki = Fake("vocawiki", RICH, priority=10)
        with cache_mod.Cache(self.home + "/c.db") as cache:
            rs = R.Resolver([lrclib, wiki], cache=cache)
            q = TrackQuery.simple("黒うさP", "千本桜")
            first = rs.resolve(q)
            second = rs.resolve(q)
            third = rs.resolve(q, use_cache=False)
        self.assertFalse(first.from_cache)
        self.assertTrue(second.from_cache)
        self.assertEqual(second.doc.to_dict(), first.doc.to_dict())
        self.assertEqual(second.used, first.used)
        self.assertFalse(third.from_cache)
        self.assertEqual(lrclib.fetched, 2)

    def test_not_found_is_not_cached(self):
        with cache_mod.Cache(self.home + "/c.db") as cache:
            rs = R.Resolver([Fake("lrclib", None)], cache=cache)
            rs.resolve(TrackQuery.simple("x", "y"))
            self.assertEqual(cache.stats()["lyrics_cache"], 0)


if __name__ == "__main__":
    unittest.main()
