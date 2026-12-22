import json
import unittest
from pathlib import Path

from app.core.cache import Cache
from app.core.http import HttpClient, HttpError, RawResponse, RecordingTransport, ReplayTransport, TransportError
from app.core.lyrics import lrc
from app.core.lyrics.base import Candidate, ProviderError, TrackQuery
from app.core.lyrics.match import rank, split_credit
from app.core.lyrics.providers import vocawiki as vw
from tests.helpers import TempHome

FX = Path(__file__).parent / "fixtures"
PAGE_JA = (FX / "wiki_page_ja.wikitext").read_text(encoding="utf-8")
PAGE_EN = (FX / "wiki_page_en.wikitext").read_text(encoding="utf-8")
PAGE_REAL = (FX / "wiki_page_real_shape.wikitext").read_text(encoding="utf-8")
NO_TABLE = "'''Test Song''' may refer to several songs."


class FakeWiki:

    def __init__(self, pages, prefix=None, title_search=None, fail=None):
        self.pages, self.prefix, self.title_search, self.fail = pages, prefix or {}, title_search or {}, fail
        self.calls = []

    def send(self, method, url, params, headers, timeout):
        self.calls.append(dict(params))
        if self.fail:
            raise self.fail
        if params["action"] == "parse":
            text = self.pages.get(params["page"])
            body = {"parse": {"title": params["page"], "wikitext": {"*": text}}} if text is not None else {
                "error": {"code": "missingtitle"}}
        elif params["list"] == "prefixsearch":
            body = {"query": {"prefixsearch": [{"title": t} for t in self.prefix.get(params["pssearch"], [])]}}
        else:
            body = {"query": {"search": [{"title": t} for t in self.title_search.get(params["srsearch"], [])]}}
        return RawResponse(200, {}, json.dumps(body, ensure_ascii=False))

    def close(self):
        pass

    def kinds(self):
        return [c.get("list") or c["action"] for c in self.calls]


def provider(fake, **kw):
    client = HttpClient(transport=fake, intervals={}, retries=0, cache=kw.pop("cache", None))
    return vw.VocaWikiProvider(client, **kw)


class SearchTitleTest(unittest.TestCase):
    def test_strips_decorations(self):
        self.assertEqual(vw.search_title("Senbonzakura (feat. Hatsune Miku)"), "Senbonzakura")
        self.assertEqual(vw.search_title("Song [Remastered 2020]"), "Song")
        self.assertEqual(vw.search_title("Song (Live Ver.)"), "Song")
        self.assertEqual(vw.search_title("Song ft. Miku"), "Song")
        self.assertEqual(vw.search_title("「千本桜」"), "千本桜")
        self.assertEqual(vw.search_title('"Quoted Title" extra'), "Quoted Title")

    def test_plain_title_is_untouched(self):
        self.assertEqual(vw.search_title("World is Mine"), "World is Mine")

    def test_split_credit_helper(self):
        self.assertEqual(split_credit("Kurousa-P feat. Hatsune Miku"), ["Kurousa-P", "Hatsune Miku"])
        self.assertEqual(split_credit(""), [])


class ParseTest(unittest.TestCase):
    def setUp(self):
        self.rows = vw.parse_rows(PAGE_JA)

    def test_rows(self):
        self.assertEqual(len(self.rows), 5)
        self.assertEqual(self.rows[0], ("テスト行その一", "Tesuto gyō sono ichi", "Test line one"))

    def test_markup_is_cleaned(self):
        self.assertEqual(self.rows[1], ("テスト行その二番", "Tesuto gyō sono ni", "Test line two"))

    def test_br_row_is_a_stanza_break(self):
        self.assertEqual(self.rows[2], vw.BLANK)

    def test_shared_row_copies_text_into_every_column(self):
        self.assertEqual(self.rows[3], ("La la la", "La la la", "La la la"))

    def test_cells_on_separate_lines_and_missing_english(self):
        self.assertEqual(self.rows[4], ("テスト行その三", "Tesuto gyō sono san", ""))

    def test_trailing_blank_row_is_removed(self):
        self.assertNotEqual(self.rows[-1], vw.BLANK)

    def test_no_table(self):
        self.assertIsNone(vw.parse_rows(NO_TABLE))
        self.assertFalse(vw.has_lyrics_table(NO_TABLE))
        self.assertFalse(vw.has_lyrics_table(None))
        self.assertTrue(vw.has_lyrics_table(PAGE_JA))

    def test_language(self):
        self.assertEqual(vw.page_language(PAGE_JA), "japanese")
        self.assertEqual(vw.language_code("japanese"), "ja")
        self.assertEqual(vw.language_code("english"), "en")
        self.assertIsNone(vw.language_code(""))


class CleanCellTest(unittest.TestCase):
    def test_footnotes_are_dropped_with_their_text(self):
        self.assertEqual(vw.clean_cell('Line<ref>A note, with "quotes".</ref>'), "Line")
        self.assertEqual(vw.clean_cell('Line<ref name="a" />'), "Line")
        self.assertEqual(vw.clean_cell('Line<ref name="m">two\nlines</ref> end'), "Line end")

    def test_ruby_keeps_the_base_text(self):
        self.assertEqual(vw.clean_cell("{{ruby|青藍|せいらん}}の空"), "青藍の空")
        self.assertEqual(vw.clean_cell("{{Ruby | 随 | まにま }}に"), "随に")

    def test_external_links_keep_their_label(self):
        self.assertEqual(vw.clean_cell("Begone - [https://en.wikipedia.org/wiki/X ICBM]"), "Begone - ICBM")
        self.assertEqual(vw.clean_cell("Text [https://example.org/a] end"), "Text  end")

    def test_other_templates_and_links(self):
        self.assertEqual(vw.clean_cell("{{utaite|Foo}}A [[Page|label]] and [[Plain]]"), "A label and Plain")


class RealShapeTest(unittest.TestCase):

    def test_table_with_template_class_and_row_attributes_parses(self):
        rows = vw.parse_rows(PAGE_REAL)
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0], ("テスト一行目", "tesuto ichigyoume", "Test line one"))

    def test_ruby_notes_and_links_are_cleaned(self):
        rows = vw.parse_rows(PAGE_REAL)
        self.assertEqual(rows[1], ("試験二行目", "shiken nigyoume", "Test line two"))
        self.assertEqual(rows[2], vw.BLANK)
        self.assertEqual(rows[3], ("テスト三行目　link", "tesuto sangyoume", "Test line three -"))

    def test_only_the_first_tab_is_used(self):
        doc = vw.parse_page(PAGE_REAL)
        self.assertNotIn("別バージョン", [l.text for l in doc.lines])
        self.assertEqual(doc.language, "ja")

    def test_footnote_spanning_lines_does_not_leak(self):
        self.assertEqual(vw.parse_rows(PAGE_REAL)[3][2], "Test line three -")

    def test_no_markup_survives_anywhere(self):
        for row in vw.parse_rows(PAGE_REAL):
            for cell in row:
                for bad in ("<", "{{", "[[", "http", "ref"):
                    self.assertNotIn(bad, cell)

    def test_provider_accepts_it_through_a_plain_page_name(self):
        fake = FakeWiki({"Test Song": PAGE_REAL}, prefix={"Test Song": ["Test Song"]})
        found = provider(fake).search(TrackQuery.simple("Test Producer", "Test Song"))
        self.assertEqual((found[0].artist, found[0].extra["lines"]), ("Test Producer", 4))


class DocTest(unittest.TestCase):
    def test_japanese_page(self):
        doc = vw.parse_page(PAGE_JA)
        self.assertFalse(doc.synced)
        self.assertEqual(doc.source, "vocawiki")
        self.assertEqual(doc.language, "ja")
        self.assertEqual(len(doc.lines), 5)
        first = doc.lines[0]
        self.assertEqual((first.t, first.text, first.romaji, first.translation),
                         (None, "テスト行その一", "Tesuto gyō sono ichi", "Test line one"))
        self.assertEqual(doc.lines[2].text, "")

    def test_shared_line_has_no_duplicate_romaji_or_translation(self):
        line = vw.parse_page(PAGE_JA).lines[3]
        self.assertEqual((line.text, line.romaji, line.translation), ("La la la", None, None))

    def test_missing_english_is_none(self):
        self.assertIsNone(vw.parse_page(PAGE_JA).lines[4].translation)

    def test_english_song_keeps_the_latin_cell(self):
        doc = vw.parse_page(PAGE_EN)
        self.assertEqual([l.text for l in doc.lines], ["English test line one", "English test line two"])
        self.assertEqual(doc.language, "en")
        self.assertFalse(doc.has_romaji or doc.has_translation)

    def test_language_guessed_from_script_when_page_has_none(self):
        text = "{| class=\"lyrics table\"\n|-\n| 日本語の行 || Nihongo no gyō || A line\n|}"
        self.assertEqual(vw.parse_page(text).lines[0].text, "日本語の行")
        latin = "{| class=\"lyrics table\"\n|-\n| Just english || ||\n|}"
        self.assertEqual(vw.parse_page(latin).lines[0].romaji, None)

    def test_every_mode_renders(self):
        doc = vw.parse_page(PAGE_JA)
        self.assertEqual(lrc.available_modes(doc), ["jp", "romaji", "jp_romaji", "en", "both"])
        texts = [l.text for l in lrc.render(doc, "both").lines]
        self.assertEqual(texts[:3], ["テスト行その一", "Tesuto gyō sono ichi", "Test line one"])
        self.assertEqual(lrc.to_plain(lrc.render(doc, "jp")).splitlines()[0], "テスト行その一")

    def test_empty_table_gives_none(self):
        self.assertIsNone(vw.parse_page("{| class=\"lyrics table\"\n|-\n|}"))


class SearchTest(unittest.TestCase):
    def pages(self):
        return {
            "Test Song/Test Producer": PAGE_JA,
            "Test Song/Other Person": PAGE_JA,
            "Test Song (disambiguation)": NO_TABLE,
            "Test Song": PAGE_EN,
        }

    def test_finds_page_for_the_right_producer_only(self):
        fake = FakeWiki(self.pages(), prefix={"Test Song": ["Test Song/Test Producer", "Test Song/Other Person",
                                                           "Test Song (disambiguation)"]})
        found = provider(fake).search(TrackQuery.simple("Test Producer feat. Miku", "Test Song"))
        self.assertEqual([c.id for c in found], ["Test Song/Test Producer"])
        c = found[0]
        self.assertEqual((c.provider, c.title, c.artist), ("vocawiki", "Test Song", "Test Producer"))
        self.assertEqual((c.extra["lines"], c.extra["language"]), (5, "ja"))
        self.assertFalse(c.synced)
        json.dumps(c.to_dict())

    def test_pages_without_a_lyrics_table_are_skipped(self):
        fake = FakeWiki(self.pages(), prefix={"Test Song": ["Test Song (disambiguation)"]})
        self.assertEqual(provider(fake).search(TrackQuery.simple("", "Test Song")), [])

    def test_wrong_title_is_filtered(self):
        fake = FakeWiki(self.pages(), prefix={"Test Song": ["Completely Different"]})
        self.assertEqual(provider(fake).search(TrackQuery.simple("", "Test Song")), [])
        self.assertEqual(fake.kinds(), ["prefixsearch"])

    def test_falls_back_to_title_search_when_prefix_is_empty(self):
        fake = FakeWiki(self.pages(), title_search={"Test Song": ["Test Song/Test Producer"]})
        found = provider(fake).search(TrackQuery.simple("Test Producer", "Test Song"))
        self.assertEqual(fake.kinds(), ["prefixsearch", "search", "parse"])
        self.assertEqual(len(found), 1)

    def test_no_artist_accepts_any_producer_page(self):
        fake = FakeWiki(self.pages(), prefix={"Test Song": ["Test Song/Test Producer", "Test Song/Other Person"]})
        self.assertEqual(len(provider(fake).search(TrackQuery.simple("", "Test Song"))), 2)

    def test_plain_page_is_matched_to_artist_through_its_text(self):
        fake = FakeWiki({"Test Song": PAGE_JA}, prefix={"Test Song": ["Test Song"]})
        found = provider(fake).search(TrackQuery.simple("Test Producer", "Test Song"))
        self.assertEqual(found[0].artist, "Test Producer")
        found = provider(fake).search(TrackQuery.simple("Somebody Else", "Test Song"))
        self.assertEqual(found[0].artist, "")

    def test_artist_verified_pages_come_first(self):
        fake = FakeWiki({"Test Song": PAGE_EN, "Test Song/Test Producer": PAGE_JA},
                        prefix={"Test Song": ["Test Song", "Test Song/Test Producer"]})
        found = provider(fake).search(TrackQuery.simple("Test Producer", "Test Song"))
        self.assertEqual([c.id for c in found], ["Test Song/Test Producer", "Test Song"])

    def test_title_aliases_stop_at_first_success(self):
        pages = {"千本桜/Test Producer": PAGE_JA}
        fake = FakeWiki(pages, prefix={"千本桜": ["千本桜/Test Producer"]})
        q = TrackQuery(titles=["Senbonzakura", "千本桜", "Another"], artists=["Test Producer"])
        found = provider(fake).search(q)
        self.assertEqual([c.id for c in found], ["千本桜/Test Producer"])
        self.assertNotIn("Another", [c.get("pssearch") for c in fake.calls])

    def test_max_pages_limits_downloads(self):
        names = [f"Test Song/P{i}" for i in range(6)]
        fake = FakeWiki({n: PAGE_JA for n in names}, prefix={"Test Song": names})
        provider(fake, max_pages=2).search(TrackQuery.simple("", "Test Song"))
        self.assertEqual(fake.kinds().count("parse"), 2)

    def test_result_ranks_as_a_good_match(self):
        fake = FakeWiki(self.pages(), prefix={"Test Song": ["Test Song/Test Producer"]})
        q = TrackQuery.simple("Test Producer feat. Miku", "Test Song")
        ranked = rank(q, provider(fake).search(q))
        self.assertEqual(len(ranked), 1)
        self.assertGreaterEqual(ranked[0].score, 0.95)

    def test_network_failure_becomes_provider_error(self):
        fake = FakeWiki({}, fail=TransportError("down"))
        with self.assertRaises(ProviderError):
            provider(fake).search(TrackQuery.simple("", "Test Song"))

    def test_api_error_object_is_handled(self):
        fake = FakeWiki({}, prefix={"Test Song": ["Test Song/Test Producer"]})
        self.assertEqual(provider(fake).search(TrackQuery.simple("", "Test Song")), [])

    def test_parse_request_follows_redirects_and_asks_for_json(self):
        fake = FakeWiki(self.pages(), prefix={"Test Song": ["Test Song/Test Producer"]})
        provider(fake).search(TrackQuery.simple("Test Producer", "Test Song"))
        parse = next(c for c in fake.calls if c["action"] == "parse")
        self.assertEqual((parse["redirects"], parse["format"], parse["prop"]), (1, "json", "wikitext"))


class FetchTest(unittest.TestCase):
    def test_fetch_returns_doc(self):
        fake = FakeWiki({"Test Song/Test Producer": PAGE_JA})
        cand = Candidate("vocawiki", "Test Song/Test Producer", "Test Song", extra={"page": "Test Song/Test Producer"})
        doc = provider(fake).fetch(cand)
        self.assertEqual(len(doc.lines), 5)
        self.assertEqual(doc.source, "vocawiki")

    def test_fetch_uses_id_when_extra_is_missing(self):
        fake = FakeWiki({"P": PAGE_JA})
        self.assertEqual(len(provider(fake).fetch(Candidate("vocawiki", "P", "T")).lines), 5)

    def test_missing_page(self):
        with self.assertRaises(ProviderError):
            provider(FakeWiki({})).fetch(Candidate("vocawiki", "Nope", "T"))

    def test_page_without_table(self):
        with self.assertRaises(ProviderError):
            provider(FakeWiki({"X": NO_TABLE})).fetch(Candidate("vocawiki", "X", "T"))

    def test_http_error_becomes_provider_error(self):
        class Boom:
            def send(self, *a):
                return RawResponse(500, {}, "")

            def close(self):
                pass

        client = HttpClient(transport=Boom(), intervals={}, retries=0)
        with self.assertRaises(ProviderError):
            vw.VocaWikiProvider(client).fetch(Candidate("vocawiki", "X", "T"))


class CachingTest(TempHome):
    def test_second_search_hits_the_cache(self):
        fake = FakeWiki({"Test Song/Test Producer": PAGE_JA}, prefix={"Test Song": ["Test Song/Test Producer"]})
        with Cache(":memory:") as cache:
            p = provider(fake, cache=cache, ttl=3600)
            q = TrackQuery.simple("Test Producer", "Test Song")
            p.search(q)
            n = len(fake.calls)
            p.search(q)
            p.fetch(p.search(q)[0])
            self.assertEqual(len(fake.calls), n)

    def test_no_ttl_no_cache(self):
        fake = FakeWiki({"Test Song/Test Producer": PAGE_JA}, prefix={"Test Song": ["Test Song/Test Producer"]})
        with Cache(":memory:") as cache:
            p = provider(fake, cache=cache, ttl=None)
            p.search(TrackQuery.simple("", "Test Song"))
            n = len(fake.calls)
            p.search(TrackQuery.simple("", "Test Song"))
            self.assertEqual(len(fake.calls), 2 * n)


class RecordReplayTest(TempHome):
    def test_record_then_replay_gives_same_result(self):
        import os

        fake = FakeWiki({"Test Song/Test Producer": PAGE_JA}, prefix={"Test Song": ["Test Song/Test Producer"]})
        folder = os.path.join(self.home, "rec")
        rec = HttpClient(transport=RecordingTransport(fake, folder), intervals={}, retries=0)
        q = TrackQuery.simple("Test Producer", "Test Song")
        first = vw.VocaWikiProvider(rec).search(q)
        self.assertEqual(len(list(Path(folder).glob("*.json"))), 2)

        replay = ReplayTransport(folder)
        second = vw.VocaWikiProvider(HttpClient(transport=replay, intervals={}, retries=0)).search(q)
        self.assertEqual([c.to_dict() for c in first], [c.to_dict() for c in second])
        self.assertEqual(replay.misses, [])

    def test_unrecorded_request_is_a_404_and_remembered(self):
        import os

        folder = os.path.join(self.home, "empty")
        os.makedirs(folder)
        replay = ReplayTransport(folder)
        self.assertEqual(len(replay), 0)
        with self.assertRaises(ProviderError):
            vw.VocaWikiProvider(HttpClient(transport=replay, intervals={}, retries=0)).search(
                TrackQuery.simple("", "Test Song"))
        self.assertEqual(len(replay.misses), 1)

    def test_bundled_replay_fixture(self):
        replay = ReplayTransport(FX / "wiki_replay")
        self.assertEqual(len(replay), 3)
        p = vw.VocaWikiProvider(HttpClient(transport=replay, intervals={}, retries=0))
        found = p.search(TrackQuery.simple("Test Producer feat. Hatsune Miku", "Test Song"))
        self.assertEqual([c.id for c in found], ["Test Song/Test Producer"])
        self.assertEqual(replay.misses, [])


if __name__ == "__main__":
    unittest.main()
