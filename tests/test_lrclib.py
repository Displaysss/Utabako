import json
import os
import unittest
from pathlib import Path

from app.core.cache import Cache
from app.core.http import HttpClient, RawResponse, RecordingTransport, ReplayTransport, TransportError
from app.core.lyrics import lrc
from app.core.lyrics.base import Candidate, ProviderError, TrackQuery
from app.core.lyrics.match import rank
from app.core.lyrics.providers import lrclib as lb
from tests.helpers import TempHome

FX = Path(__file__).parent / "fixtures"
ITEMS = json.loads((FX / "lrclib_search_test_song.json").read_text(encoding="utf-8"))
BY_ID = {i["id"]: i for i in ITEMS}
CREDIT = "Test Producer feat. Hatsune Miku"
SYNCED = BY_ID[101]["syncedLyrics"]


class FakeLrclib:

    def __init__(self, exact=None, search=None, by_id=None, fail=None, status=200):
        self.exact, self.search_results, self.by_id = exact or {}, search or {}, by_id or {}
        self.fail, self.status, self.calls = fail, status, []

    def send(self, method, url, params, headers, timeout):
        path = url.split("lrclib.net", 1)[1]
        self.calls.append((path, dict(params or {})))
        if self.fail:
            raise self.fail
        if self.status != 200:
            return RawResponse(self.status, {}, "")
        if path == "/api/get":
            item = self.exact.get((params["track_name"], params["artist_name"]))
            return RawResponse(200, {}, json.dumps(item)) if item else RawResponse(404, {}, "")
        if path == "/api/search":
            return RawResponse(200, {}, json.dumps(self.search_results.get(params["q"], [])))
        if path.startswith("/api/get/"):
            item = self.by_id.get(int(path.rsplit("/", 1)[1]))
            return RawResponse(200, {}, json.dumps(item)) if item else RawResponse(404, {}, "")
        return RawResponse(404, {}, "")

    def close(self):
        pass

    def paths(self):
        return [c[0] for c in self.calls]


def provider(fake, cache=None, **kw):
    return lb.LrclibProvider(HttpClient(transport=fake, intervals={}, retries=0, cache=cache), **kw)


class ItemTest(unittest.TestCase):
    def test_candidate_fields(self):
        c = lb.candidate_from_item(BY_ID[101])
        self.assertEqual((c.provider, c.id, c.title, c.artist, c.album, c.duration, c.synced),
                         ("lrclib", "101", "Test Song", CREDIT, "Test Album", 252.0, True))
        self.assertTrue(c.extra["word_sync"])
        self.assertFalse(lb.candidate_from_item(BY_ID[102]).synced)
        json.dumps(c.to_dict())

    def test_has_lyrics(self):
        self.assertTrue(lb.has_lyrics(BY_ID[102]))
        self.assertFalse(lb.has_lyrics(BY_ID[103]))

    def test_synced_item_becomes_synced_doc(self):
        doc = lb.item_to_doc(BY_ID[101])
        self.assertTrue(doc.synced)
        self.assertEqual([(l.t, l.text) for l in doc.lines][:2], [(12.4, "Test line one"), (16.85, "Test line two")])
        self.assertEqual(len(doc.lines), 4)
        self.assertEqual(doc.source, "lrclib")

    def test_plain_item_becomes_unsynced_doc(self):
        doc = lb.item_to_doc(BY_ID[102])
        self.assertFalse(doc.synced)
        self.assertEqual([l.text for l in doc.lines], ["Test line one", "Test line two", "", "Test line three"])

    def test_unparseable_synced_falls_back_to_plain(self):
        doc = lb.item_to_doc({"syncedLyrics": "[ar:x]", "plainLyrics": "Just text"})
        self.assertEqual([l.text for l in doc.lines], ["Just text"])

    def test_no_lyrics_raises(self):
        with self.assertRaises(ProviderError):
            lb.item_to_doc(BY_ID[103])


class ExactLookupTest(unittest.TestCase):
    def test_exact_hit_is_returned_alone(self):
        fake = FakeLrclib(exact={("Test Song", CREDIT): BY_ID[101]})
        found = provider(fake).search(TrackQuery.simple(CREDIT, "Test Song", 252))
        self.assertEqual([c.id for c in found], ["101"])
        self.assertEqual(fake.paths(), ["/api/get"])
        self.assertEqual(fake.calls[0][1], {"track_name": "Test Song", "artist_name": CREDIT, "duration": 252})

    def test_artist_variants_are_tried_and_404_is_a_miss(self):
        fake = FakeLrclib(exact={("Test Song", "Test Producer"): BY_ID[101]})
        found = provider(fake).search(TrackQuery.simple(CREDIT, "Test Song", 252.4))
        self.assertEqual([c.id for c in found], ["101"])
        self.assertEqual([c[1]["artist_name"] for c in fake.calls], [CREDIT, "Test Producer"])
        self.assertEqual(fake.calls[0][1]["duration"], 252)

    def test_no_duration_skips_the_exact_lookup(self):
        fake = FakeLrclib(search={"Test Song Test Producer": [BY_ID[101]]})
        provider(fake).search(TrackQuery.simple(CREDIT, "Test Song"))
        self.assertNotIn("/api/get", fake.paths())

    def test_entry_without_lyrics_is_not_accepted(self):
        fake = FakeLrclib(exact={("Test Song", CREDIT): BY_ID[103]})
        self.assertEqual(provider(fake).search(TrackQuery.simple(CREDIT, "Test Song", 252)) , [])

    def test_exact_attempts_are_capped(self):
        q = TrackQuery(titles=["A", "B", "C"], artists=["X", "Y"], duration=100)
        fake = FakeLrclib()
        provider(fake, max_get=3).search(q)
        self.assertEqual(fake.paths().count("/api/get"), 3)


class SearchTest(unittest.TestCase):
    def test_falls_through_queries_until_one_has_lyrics(self):
        fake = FakeLrclib(search={"Test Song": ITEMS})
        found = provider(fake).search(TrackQuery.simple("Test Producer", "Test Song"))
        self.assertEqual([c["q"] for p, c in fake.calls], ["Test Song Test Producer", "Test Song"])
        self.assertEqual([c.id for c in found], ["101", "102", "104", "105", "106"])

    def test_stops_at_first_query_with_results(self):
        fake = FakeLrclib(search={"Test Song Test Producer": [BY_ID[101]], "Test Song": ITEMS})
        found = provider(fake).search(TrackQuery.simple("Test Producer", "Test Song"))
        self.assertEqual([c.id for c in found], ["101"])
        self.assertEqual(len(fake.calls), 1)

    def test_keeps_searching_when_a_batch_has_no_plausible_match(self):
        junk = {**BY_ID[105], "id": 900}
        fake = FakeLrclib(search={"Test Song Test Producer": [junk], "Test Song": [BY_ID[101]]})
        q = TrackQuery.simple("Test Producer", "Test Song", 252)
        found = provider(fake).search(q)
        self.assertEqual([c.id for c in found], ["900", "101"])
        self.assertEqual(fake.paths().count("/api/search"), 2)

    def test_accented_titles_also_try_the_plain_spelling(self):
        fake = FakeLrclib()
        provider(fake).search(TrackQuery.simple("Artist", "Café Song"))
        queries = [c["q"] for p, c in fake.calls]
        self.assertIn("Cafe Song", queries)
        self.assertEqual(queries[0], "Café Song Artist")

    def test_decorated_title_is_cleaned_for_search(self):
        fake = FakeLrclib()
        provider(fake).search(TrackQuery.simple("", "Test Song (feat. Miku)"))
        self.assertEqual(fake.calls[0][1]["q"], "Test Song")

    def test_aliases_are_searched(self):
        fake = FakeLrclib(search={"千本桜": [BY_ID[101]]})
        q = TrackQuery(titles=["Senbonzakura", "千本桜"], artists=[])
        self.assertEqual(len(provider(fake).search(q)), 1)

    def test_duplicates_and_result_cap(self):
        many = [{**BY_ID[102], "id": i} for i in range(30)] + [BY_ID[102]]
        fake = FakeLrclib(search={"Test Song": many})
        self.assertEqual(len(provider(fake, max_results=5).search(TrackQuery.simple("", "Test Song"))), 5)
        dup = [BY_ID[101], BY_ID[101]]
        fake = FakeLrclib(search={"Test Song": dup})
        self.assertEqual(len(provider(fake).search(TrackQuery.simple("", "Test Song"))), 1)

    def test_nothing_found(self):
        self.assertEqual(provider(FakeLrclib()).search(TrackQuery.simple("A", "B")), [])

    def test_search_budget_is_capped(self):
        fake = FakeLrclib()
        provider(fake, max_searches=2).search(TrackQuery(titles=["A", "B", "C"], artists=["X"]))
        self.assertEqual(len(fake.calls), 2)

    def test_ranking_prefers_synced_exact_and_drops_junk(self):
        fake = FakeLrclib(search={"Test Song": ITEMS})
        q = TrackQuery.simple(CREDIT, "Test Song", 252)
        ranked = rank(q, provider(fake).search(q), include_rejected=True)
        ok = [m.candidate.id for m in ranked if m.accepted]
        self.assertEqual(ok[:2], ["101", "102"])
        rejected = {m.candidate.id for m in ranked if not m.accepted}
        self.assertIn("105", rejected)
        self.assertIn("106", rejected)
        karaoke = next(m for m in ranked if m.candidate.id == "104")
        self.assertGreater(karaoke.penalty, 0)


class ErrorsTest(unittest.TestCase):
    def test_network_failure(self):
        with self.assertRaises(ProviderError):
            provider(FakeLrclib(fail=TransportError("down"))).search(TrackQuery.simple("A", "B", 100))

    def test_server_error(self):
        with self.assertRaises(ProviderError):
            provider(FakeLrclib(status=500)).search(TrackQuery.simple("A", "B"))

    def test_non_list_search_answer_is_ignored(self):
        class Odd:
            def send(self, *a):
                return RawResponse(200, {}, '{"unexpected": true}')

            def close(self):
                pass

        self.assertEqual(provider(Odd()).search(TrackQuery.simple("A", "B")), [])


class FetchTest(unittest.TestCase):
    def test_fetch_uses_lyrics_carried_by_the_candidate(self):
        fake = FakeLrclib()
        doc = provider(fake).fetch(lb.candidate_from_item(BY_ID[101]))
        self.assertTrue(doc.synced)
        self.assertEqual(fake.calls, [])

    def test_fetch_by_id_when_candidate_has_no_lyrics(self):
        fake = FakeLrclib(by_id={101: BY_ID[101]})
        doc = provider(fake).fetch(Candidate("lrclib", "101", "Test Song"))
        self.assertEqual(len(doc.lines), 4)
        self.assertEqual(fake.paths(), ["/api/get/101"])

    def test_fetch_unknown_id(self):
        with self.assertRaises(ProviderError):
            provider(FakeLrclib()).fetch(Candidate("lrclib", "999", "x"))

    def test_fetched_doc_renders_to_the_expected_lrc(self):
        doc = provider(FakeLrclib()).fetch(lb.candidate_from_item(BY_ID[101]))
        self.assertEqual(lrc.to_lrc(lrc.render(doc, "jp")).splitlines()[:2],
                         ["[00:12.40]Test line one", "[00:16.85]Test line two"])


class CachingAndReplayTest(TempHome):
    def test_second_search_hits_the_cache(self):
        fake = FakeLrclib(exact={("Test Song", CREDIT): BY_ID[101]})
        with Cache(":memory:") as cache:
            p = provider(fake, cache=cache, ttl=3600)
            q = TrackQuery.simple(CREDIT, "Test Song", 252)
            p.search(q)
            p.search(q)
            self.assertEqual(len(fake.calls), 1)

    def test_record_then_replay_gives_same_result(self):
        fake = FakeLrclib(search={"Test Song": ITEMS})
        folder = os.path.join(self.home, "rec")
        q = TrackQuery.simple("Test Producer", "Test Song")
        rec = HttpClient(transport=RecordingTransport(fake, folder), intervals={}, retries=0)
        first = lb.LrclibProvider(rec).search(q)
        replay = ReplayTransport(folder)
        second = lb.LrclibProvider(HttpClient(transport=replay, intervals={}, retries=0)).search(q)
        self.assertEqual([c.to_dict() for c in first], [c.to_dict() for c in second])
        self.assertEqual(replay.misses, [])

    def test_bundled_replay_fixture(self):
        replay = ReplayTransport(FX / "lrclib_replay")
        q = TrackQuery.simple(CREDIT, "Test Song", 252)
        found = lb.LrclibProvider(HttpClient(transport=replay, intervals={}, retries=0)).search(q)
        self.assertEqual([c.id for c in found], ["101", "102", "104", "105", "106"])
        self.assertEqual(replay.misses, [])


if __name__ == "__main__":
    unittest.main()
