import json
import os
import unittest
from pathlib import Path

from app.core.http import HttpClient, RawResponse, RecordingTransport, ReplayTransport, TransportError
from app.core.lyrics import lrc
from app.core.lyrics.base import Candidate, ProviderError, TrackQuery
from app.core.lyrics.match import rank
from app.core.lyrics.providers import vocadb as vd
from tests.helpers import TempHome

FX = Path(__file__).parent / "fixtures"
ITEMS = json.loads((FX / "vocadb_songs_test_song.json").read_text(encoding="utf-8"))
BY_ID = {i["id"]: i for i in ITEMS}
CREDIT = "Test Producer feat. Hatsune Miku"


class FakeVocadb:

    def __init__(self, search=None, by_id=None, fail=None, status=200):
        self.search_results, self.by_id, self.fail, self.status, self.calls = search or {}, by_id or {}, fail, status, []

    def send(self, method, url, params, headers, timeout):
        path = url.split("vocadb.net", 1)[1]
        self.calls.append((path, dict(params or {})))
        if self.fail:
            raise self.fail
        if self.status != 200:
            return RawResponse(self.status, {}, "")
        if path == "/api/songs":
            items = self.search_results.get(params["query"], [])
            return RawResponse(200, {}, json.dumps({"items": items, "totalCount": len(items)}))
        if path.startswith("/api/songs/"):
            item = self.by_id.get(int(path.rsplit("/", 1)[1]))
            return RawResponse(200, {}, json.dumps(item)) if item else RawResponse(404, {}, "")
        return RawResponse(404, {}, "")

    def close(self):
        pass

    def paths(self):
        return [p for p, _ in self.calls]


def provider(fake, **kw):
    return vd.VocaDbProvider(HttpClient(transport=fake, intervals={}, retries=0), **kw)


class HelpersTest(unittest.TestCase):
    def test_credits_and_aliases(self):
        c = vd.credits(BY_ID[1001])
        self.assertEqual(c.producers, ["Test Producer"])
        self.assertEqual(c.producer_aliases, ["Test P", "テストP"])
        self.assertEqual(c.vocalists, ["Hatsune Miku"])

    def test_display_title_is_bilingual(self):
        self.assertEqual(vd._display_title(BY_ID[1001]), "テスト曲 (Tesuto Kyoku)")
        self.assertEqual(vd._display_title(BY_ID[1002]), "Test Song")

    def test_all_names(self):
        self.assertEqual(vd.all_names(BY_ID[1001]), ["テスト曲", "Tesuto Kyoku", "Test Song"])

    def test_has_lyrics(self):
        self.assertTrue(vd.has_lyrics(BY_ID[1001]))
        self.assertFalse(vd.has_lyrics(BY_ID[1003]))
        self.assertFalse(vd.has_lyrics({"lyrics": [{"translationType": "Translation", "value": "x"}]}))

    def test_candidate_fields(self):
        c = vd.candidate_from_item(BY_ID[1001])
        self.assertEqual((c.provider, c.id, c.duration, c.album), ("vocadb", "1001", 252.0, "Test Album"))
        self.assertEqual(c.artist, "Test Producer feat. Hatsune Miku (Test P, テストP)")
        self.assertEqual((c.extra["lines"], c.extra["language"], c.extra["year"]), (6, "ja", 2012))
        json.dumps(c.to_dict())

    def test_older_api_shape_with_language_field(self):
        item = {"id": 5, "defaultName": "x", "lyrics": [{"language": "Japanese", "translationType": "Original", "value": "あ"}]}
        self.assertEqual(vd.lyric_stats(item), (1, "ja"))


class AlignTest(unittest.TestCase):
    def test_same_count(self):
        self.assertEqual(vd.align(["a", "b"], ["1", "2"]), ["1", "2"])

    def test_blank_lines_may_differ_when_text_lines_match(self):
        self.assertEqual(vd.align(["a", "", "b"], ["1", "2"]), ["1", None, "2"])

    def test_stanza_with_different_size_is_left_empty(self):
        got = vd.align(["a", "b", "", "c", "d"], ["1", "2", "", "3"])
        self.assertEqual(got, ["1", "2", None, None, None])

    def test_unfittable_sizes_give_nothing(self):
        self.assertEqual(vd.align(["a", "b", "", "c"], ["1", "", "2", "3", "4"]), [None] * 4)

    def test_merged_stanzas_in_other_block(self):
        self.assertEqual(vd.align(["a", "", "b", "", "c"], ["1", "2", "", "3", "4"]), ["1", None, "2", None, None])

    def test_split_halves_are_joined_and_stanzas_merged(self):
        orig = ["l1", "l2", "", "a\u3000b", "c\u3000d", "", "e\u3000f", "g\u3000h"]
        other = ["r1", "r2", "", "ra", "rb", "rc", "rd", "", "re", "rf", "rg", "rh"]
        got = vd.align(orig, other)
        self.assertEqual(got, ["r1", "r2", None, "ra rb", "rc rd", None, "re rf", "rg rh"])

    def test_one_merged_line_does_not_shift_the_lines_before_or_after(self):
        orig = ["a", "b", "", "c", "d", "", "e", "f", "", "g", "h"]
        other = ["1", "2", "", "3", "4", "", "5 6", "", "7", "8"]
        self.assertEqual(vd.align(orig, other), ["1", "2", None, "3", "4", None, None, None, None, "7", "8"])

    def test_region_with_agreeing_counts_but_other_breaks_is_romaji_only(self):
        orig = ["a", "b", "c", "", "d", "", "e", "f"]
        other = ["1", "2", "", "3", "4", "", "5", "6"]
        self.assertEqual(vd.align(orig, other, anchors=True), ["1", "2", "3", None, "4", None, "5", "6"])
        self.assertEqual(vd.align(orig, other), [None, None, None, None, None, None, "5", "6"])

    def test_latin_anchor_mismatch_drops_the_region(self):
        orig = ["Look at look at me", "x", "", "y"]
        good = vd.align(orig, ["Look at look at me", "1", "", "2"], anchors=True)
        self.assertEqual(good, ["Look at look at me", "1", None, "2"])
        bad = vd.align(orig, ["Something else entirely", "1", "", "2"], anchors=True)
        self.assertEqual(bad[:2], [None, None])

    def test_ambiguous_split_is_left_empty(self):
        self.assertEqual(vd.align(["a\u3000b", "c\u3000d"], ["1", "2", "3"]), [None, None])
        self.assertEqual(vd.align(["a\u3000b", "c"], ["1", "2", "3"]), ["1 2", "3"])

    def test_same_count_but_different_stanza_layout_is_not_trusted(self):
        got = vd.align(["a", "b", "", "c", "d"], ["1", "", "2", "3", "4"])
        self.assertEqual(got, [None, None, None, None, None])
        got = vd.align(["a", "b", "", "c", "d"], ["1", "2", "", "3", "4"])
        self.assertEqual(got, ["1", "2", None, "3", "4"])

    def test_ordinary_spaces_do_not_make_a_line_splittable(self):
        self.assertEqual(vd.align(["하나! 둘! 셋!", "b"], ["1", "2", "3"]), [None, None])

    def test_footnote_markers_are_removed(self):
        self.assertEqual(vd.align(["a"], ["to the gate[1]"]), ["to the gate"])

    def test_best_aligned_block_wins(self):
        orig = ["a", "b"]
        entries = [{"translationType": "Translation", "cultureCodes": ["en"], "value": "x\ny\nz"},
                   {"translationType": "Translation", "cultureCodes": ["en"], "value": "1\n2"}]
        d = vd.entries_to_doc([{"translationType": "Original", "cultureCodes": ["ja"], "value": "あ\nい"}, *entries])
        self.assertEqual([l.translation for l in d.lines], ["1", "2"])


class DocTest(unittest.TestCase):
    def doc(self, i=1001):
        return vd.entries_to_doc([{"translationType": e["translationType"], "cultureCodes": e["cultureCodes"], "value": e["value"]}
                                  for e in BY_ID[i]["lyrics"]], "vocadb")

    def test_japanese_song_has_all_layers_and_stanza_break(self):
        d = self.doc()
        self.assertFalse(d.synced)
        self.assertEqual(d.language, "ja")
        self.assertEqual(len(d.lines), 7)
        self.assertEqual(d.lines[0].romaji, "tesuto ichigyoume")
        self.assertEqual(d.lines[0].translation, "Test line one")
        self.assertEqual(d.lines[4].text, "")
        self.assertEqual(set(lrc.available_modes(d)), {"jp", "romaji", "jp_romaji", "en", "both"})

    def test_merged_translation_stanza_is_not_misaligned(self):
        d = self.doc()
        self.assertIsNone(d.lines[5].translation)
        self.assertEqual(d.lines[5].romaji, "tesuto gogyoume")

    def test_english_song_keeps_only_its_text(self):
        d = self.doc(1002)
        self.assertEqual([(l.text, l.romaji, l.translation) for l in d.lines],
                         [("English line one", None, None), ("English line two", None, None)])

    def test_no_original_raises(self):
        with self.assertRaises(ProviderError):
            vd.entries_to_doc([{"translationType": "Translation", "value": "x"}])

    def test_romaji_equal_to_text_is_dropped(self):
        d = vd.entries_to_doc([{"translationType": "Original", "cultureCodes": ["ja"], "value": "あ"},
                               {"translationType": "Romanized", "value": "あ"}])
        self.assertIsNone(d.lines[0].romaji)


class SearchTest(unittest.TestCase):
    def test_only_songs_with_lyrics_and_request_shape(self):
        fake = FakeVocadb(search={"Test Song": ITEMS})
        found = provider(fake).search(TrackQuery.simple("Test Producer", "Test Song"))
        self.assertEqual([c.id for c in found], ["1001", "1002", "1004"])
        path, params = fake.calls[0]
        self.assertEqual((path, params["query"], params["fields"]), ("/api/songs", "Test Song", vd.FIELDS))
        self.assertEqual(len(fake.calls), 1)

    def test_find_songs_includes_songs_without_lyrics(self):
        fake = FakeVocadb(search={"Test Song": ITEMS})
        found = provider(fake).find_songs(TrackQuery.simple("Test Producer", "Test Song"))
        self.assertIn("1003", [c.id for c in found])

    def test_keeps_trying_spellings_until_plausible(self):
        fake = FakeVocadb(search={"Senbonzakura": [BY_ID[1004]], "テスト曲": [BY_ID[1001]]})
        q = TrackQuery(titles=["Senbonzakura", "テスト曲"], artists=["Test Producer"])
        found = provider(fake).search(q)
        self.assertEqual([c.id for c in found], ["1004", "1001"])
        self.assertEqual(len(fake.calls), 2)

    def test_search_budget_and_nothing_found(self):
        fake = FakeVocadb()
        self.assertEqual(provider(fake, max_searches=2).search(TrackQuery(titles=["A", "B", "C"])), [])
        self.assertEqual(len(fake.calls), 2)

    def test_ranking_uses_aliases_for_title_and_artist(self):
        fake = FakeVocadb(search={"Test Song": ITEMS})
        q = TrackQuery(titles=["Test Song"], artists=["Test P"], duration=252)
        ranked = rank(q, provider(fake).search(q), include_rejected=True)
        self.assertEqual(ranked[0].candidate.id, "1001")
        self.assertTrue(ranked[0].accepted)
        self.assertEqual(ranked[0].artist, 1.0)
        self.assertFalse(next(m for m in ranked if m.candidate.id == "1004").accepted)

    def test_japanese_title_matches_through_the_bilingual_title(self):
        q = TrackQuery(titles=["Tesuto Kyoku"], artists=[])
        m = rank(q, [vd.candidate_from_item(BY_ID[1001])])
        self.assertEqual(len(m), 1)

    def test_request_asks_for_popular_non_cover_songs(self):
        fake = FakeVocadb(search={"Test Song": ITEMS})
        provider(fake).search(TrackQuery.simple("Test Producer", "Test Song"))
        params = fake.calls[0][1]
        self.assertEqual((params["sort"], params["songTypes"]), ("RatingScore", "Original,Remaster"))

    def test_lyrics_missing_from_the_list_are_fetched_by_id(self):
        bare = {k: v for k, v in BY_ID[1001].items() if k != "lyrics"}
        fake = FakeVocadb(search={"Test Song": [bare]}, by_id={1001: BY_ID[1001]})
        p = provider(fake)
        found = p.search(TrackQuery.simple("Test Producer", "Test Song", 252))
        self.assertEqual([c.id for c in found], ["1001"])
        self.assertEqual(found[0].extra["lines"], 6)
        self.assertEqual(fake.paths(), ["/api/songs", "/api/songs/1001"])
        self.assertEqual(len(p.fetch(found[0]).lines), 7)

    def test_note_explains_an_empty_result(self):
        p = provider(FakeVocadb(search={"Test Song": [BY_ID[1003]]}, by_id={1003: BY_ID[1003]}))
        self.assertEqual(p.search(TrackQuery.simple("Test Producer", "Test Song")), [])
        self.assertIn("none has lyrics", p.last_note)
        self.assertIn("Test Song (Instrumental) [1003]", p.last_note)
        p = provider(FakeVocadb())
        p.search(TrackQuery.simple("A", "B"))
        self.assertEqual(p.last_note, "VocaDB returned no songs")

    def test_non_dict_answer_is_ignored(self):
        class Odd:
            def send(self, *a):
                return RawResponse(200, {}, "[1, 2]")

            def close(self):
                pass

        self.assertEqual(provider(Odd()).search(TrackQuery.simple("A", "B")), [])


class EnrichTest(unittest.TestCase):
    def test_enrich_query_adds_aliases_and_credits_producers_first(self):
        c = vd.candidate_from_item(BY_ID[1001])
        q = vd.enrich_query(TrackQuery.simple("Test P", "Test Song", 252), c)
        self.assertEqual(q.titles, ["Test Song", "テスト曲", "Tesuto Kyoku"])
        self.assertEqual(q.artists, ["Test Producer", "Test P", "テストP", "Hatsune Miku"])
        self.assertEqual((q.album, q.duration), ("Test Album", 252))

    def test_enrichment_fields(self):
        e = vd.enrichment(vd.candidate_from_item(BY_ID[1001]))
        self.assertEqual((e.vocadb_id, e.producers, e.vocalists, e.album, e.year),
                         (1001, ["Test Producer"], ["Hatsune Miku"], "Test Album", 2012))


class ErrorsTest(unittest.TestCase):
    def test_network_failure(self):
        with self.assertRaises(ProviderError):
            provider(FakeVocadb(fail=TransportError("down"))).search(TrackQuery.simple("A", "B"))

    def test_server_error(self):
        with self.assertRaises(ProviderError):
            provider(FakeVocadb(status=500)).search(TrackQuery.simple("A", "B"))


class FetchTest(unittest.TestCase):
    def test_fetch_uses_lyrics_carried_by_the_candidate(self):
        fake = FakeVocadb()
        doc = provider(fake).fetch(vd.candidate_from_item(BY_ID[1001]))
        self.assertEqual(len(doc.lines), 7)
        self.assertEqual(fake.calls, [])

    def test_fetch_by_id_when_candidate_has_no_lyrics(self):
        fake = FakeVocadb(by_id={1001: BY_ID[1001]})
        doc = provider(fake).fetch(Candidate("vocadb", "1001", "x"))
        self.assertEqual(doc.lines[0].translation, "Test line one")
        self.assertEqual(fake.paths(), ["/api/songs/1001"])

    def test_fetch_unknown_or_lyricless_song(self):
        with self.assertRaises(ProviderError):
            provider(FakeVocadb()).fetch(Candidate("vocadb", "999", "x"))
        with self.assertRaises(ProviderError):
            provider(FakeVocadb(by_id={1003: BY_ID[1003]})).fetch(Candidate("vocadb", "1003", "x"))


class CachingAndReplayTest(TempHome):
    def test_record_then_replay_gives_same_result(self):
        fake = FakeVocadb(search={"Test Song": ITEMS})
        folder = os.path.join(self.home, "rec")
        q = TrackQuery.simple("Test Producer", "Test Song")
        rec = HttpClient(transport=RecordingTransport(fake, folder), intervals={}, retries=0)
        first = vd.VocaDbProvider(rec).search(q)
        replay = ReplayTransport(folder)
        second = vd.VocaDbProvider(HttpClient(transport=replay, intervals={}, retries=0)).search(q)
        self.assertEqual([c.to_dict() for c in first], [c.to_dict() for c in second])
        self.assertEqual(replay.misses, [])

    def test_bundled_replay_fixture(self):
        replay = ReplayTransport(FX / "vocadb_replay")
        q = TrackQuery.simple("Test Producer", "Test Song")
        found = vd.VocaDbProvider(HttpClient(transport=replay, intervals={}, retries=0)).search(q)
        self.assertEqual([c.id for c in found], ["1001", "1002", "1004"])
        self.assertEqual(replay.misses, [])


if __name__ == "__main__":
    unittest.main()
