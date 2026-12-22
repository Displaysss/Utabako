import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from app.core.meta import search as sr
from app.core.meta import ytm
from app.core.meta.ytm import RecordingBackend, YtmError


def row(vid, title, artists, seconds, album="Album", video_type="MUSIC_VIDEO_TYPE_ATV"):
    return {"resultType": "song", "videoId": vid, "title": title, "artists": [{"name": a, "id": f"UC{a}"} for a in artists],
            "album": {"name": album, "id": f"MPREb_{vid}"}, "duration_seconds": seconds, "videoType": video_type}


ORIGINAL = row("ORIGINAL001", "Senbonzakura", ["Kurousa-P", "Hatsune Miku"], 244, "Senbonzakura - Single")
KANJI = row("KANJI000001", "千本桜", ["WhiteFlame", "初音ミク"], 244, "Hatsune Miku Best")
INSTRUMENTAL = row("INSTRUMENTAL", "Senbonzakura (Instrumental)", ["Kurousa-P"], 244)
COVER = row("COVER000001", "Senbonzakura", ["Some Cover Band"], 251)
OTHER_SONG = row("OTHERSONG01", "Another Song", ["Kurousa-P"], 200)
SHORT = row("SHORT000001", "Senbonzakura", ["Kurousa-P"], 185)


class FakeBackend:

    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def search(self, query, filter=None, limit=10):
        self.calls.append((query, filter, limit))
        value = self.answers.get(query, [])
        if isinstance(value, Exception):
            raise value
        return value

    def get_song(self, video_id):
        raise YtmError("not used")

    def get_watch_playlist(self, video_id, limit=1):
        raise YtmError("not used")

    def get_album(self, browse_id):
        raise YtmError("not used")


def ids(hits):
    return [h.meta.video_id for h in hits]


class BuildQueryTest(unittest.TestCase):
    def test_nothing_to_search(self):
        for kw in ({}, {"text": "  "}):
            with self.assertRaises(ValueError):
                sr.build_query(**kw)

    def test_credit_layout_is_split(self):
        q = sr.build_query("Kurousa-P - Senbonzakura")
        self.assertEqual((q.titles, q.artists), (["Senbonzakura"], ["Kurousa-P"]))
        self.assertEqual(q.texts()[0], "Kurousa-P - Senbonzakura")

    def test_noise_brackets_and_vocalist_are_removed(self):
        q = sr.build_query("【初音ミク】千本桜 / 黒うさP")
        self.assertEqual(q.titles, ["千本桜"])
        self.assertEqual(q.artists, ["黒うさP", "初音ミク"])
        self.assertIn("千本桜", q.texts())

    def test_unknown_order_keeps_both_sides(self):
        q = sr.build_query("YOASOBI - Idol")
        self.assertEqual(q.titles, ["YOASOBI - Idol", "YOASOBI", "Idol"])
        self.assertEqual(q.artists, [])
        self.assertEqual(q.texts(), ["YOASOBI - Idol", "Idol", "YOASOBI"])

    def test_plain_title(self):
        q = sr.build_query("senbonzakura")
        self.assertEqual((q.titles, q.artists, q.texts()), (["senbonzakura"], [], ["senbonzakura"]))

    def test_explicit_parts_and_aliases(self):
        q = sr.build_query(title="Senbonzakura", artists=["Kurousa-P feat. Hatsune Miku"], aliases=["千本桜", "senbonzakura"],
                           duration=244)
        self.assertEqual(q.titles, ["Senbonzakura", "千本桜"])
        self.assertEqual(q.artists, ["Kurousa-P", "Hatsune Miku"])
        self.assertFalse(q.free_text)
        self.assertEqual(q.texts(), ["Kurousa-P Senbonzakura", "千本桜 Kurousa-P", "Senbonzakura"])
        self.assertEqual(q.duration, 244)

    def test_texts_are_limited_and_deduplicated(self):
        q = sr.build_query(title="A", artists=["B"], aliases=["C", "D", "E"])
        self.assertEqual(len(q.texts()), 3)
        self.assertEqual(len(q.texts(1)), 1)


class ScoringTest(unittest.TestCase):
    def search(self, rows, text="Kurousa-P - Senbonzakura", **kw):
        backend = FakeBackend({text: rows})
        query = sr.build_query(text, **kw.pop("query", {}))
        return sr.search_topic(backend, query, **kw), backend

    def test_original_beats_instrumental_cover_and_other_song(self):
        result, _ = self.search([INSTRUMENTAL, COVER, OTHER_SONG, ORIGINAL])
        self.assertEqual(ids(result.hits)[0], "ORIGINAL001")
        self.assertEqual(result.best.meta.video_id, "ORIGINAL001")
        self.assertAlmostEqual(result.best.score, 1.0, places=2)
        self.assertTrue(result.best.confident)
        by_id = {h.meta.video_id: h for h in result.hits}
        self.assertLess(by_id["INSTRUMENTAL"].score, by_id["ORIGINAL001"].score)
        self.assertLess(by_id["COVER000001"].score, by_id["INSTRUMENTAL"].score)
        self.assertFalse(by_id["OTHERSONG01"].accepted)
        self.assertIn("title too different", by_id["OTHERSONG01"].reason)

    def test_rejected_results_sort_after_accepted_ones(self):
        result, _ = self.search([OTHER_SONG, COVER, ORIGINAL])
        flags = [h.accepted for h in result.hits]
        self.assertEqual(flags, sorted(flags, reverse=True))
        self.assertEqual(ids(result.accepted), ["ORIGINAL001", "COVER000001"])

    def test_youtube_music_order_breaks_ties(self):
        twin = dict(ORIGINAL, videoId="TWIN0000001")
        result, _ = self.search([twin, ORIGINAL])
        self.assertEqual(ids(result.hits), ["TWIN0000001", "ORIGINAL001"])
        self.assertEqual([h.position for h in result.hits], [1, 2])

    def test_duration_prefers_the_closer_recording(self):
        result, _ = self.search([SHORT, ORIGINAL], query={"duration": 244})
        self.assertEqual(result.best.meta.video_id, "ORIGINAL001")
        self.assertTrue(result.best.exact_length)
        short = [h for h in result.hits if h.meta.video_id == "SHORT000001"][0]
        self.assertEqual(short.duration_diff, 59)
        self.assertFalse(short.accepted)
        self.assertIn("duration differs", short.reason)

    def test_no_duration_means_no_duration_evidence(self):
        result, _ = self.search([SHORT])
        self.assertTrue(result.best.accepted)
        self.assertIsNone(result.best.duration_diff)
        self.assertFalse(result.best.exact_length)

    def test_artist_named_in_free_text_counts_for_that_result_only(self):
        result, _ = self.search([COVER, ORIGINAL], text="senbonzakura kurousa-p")
        self.assertEqual(result.best.meta.video_id, "ORIGINAL001")
        by_id = {h.meta.video_id: h for h in result.hits}
        self.assertEqual(by_id["ORIGINAL001"].match.artist, 1.0)
        self.assertIsNone(by_id["COVER000001"].match.artist)
        self.assertTrue(by_id["COVER000001"].accepted)

    def test_credit_in_either_order(self):
        yoasobi = row("YOASOBI0001", "Idol", ["YOASOBI"], 213)
        cover = row("IDOLCOVER01", "Idol", ["Someone Else"], 213)
        for text in ("YOASOBI - Idol", "Idol - YOASOBI"):
            result, _ = self.search([cover, yoasobi], text=text)
            self.assertEqual(result.best.meta.video_id, "YOASOBI0001", text)

    def test_romaji_query_needs_an_alias_for_a_japanese_title(self):
        result, _ = self.search([KANJI])
        self.assertIsNone(result.best)
        self.assertEqual(ids(result.hits), ["KANJI000001"])
        result, _ = self.search([KANJI], text="Kurousa-P - Senbonzakura", query={"aliases": ["千本桜"]})
        self.assertEqual(result.best.meta.video_id, "KANJI000001")
        self.assertTrue(result.best.accepted)

    def test_a_named_artist_must_be_confirmed_for_a_confident_pick(self):
        cover = row("IDOLCOVER01", "Idol", ["Someone Else"], 213)
        result, _ = self.search([cover], text="YOASOBI - Idol")
        self.assertTrue(result.best.accepted)
        self.assertFalse(result.best.confident)
        result, _ = self.search([cover], text="idol")
        self.assertTrue(result.best.confident)
        result, _ = self.search([KANJI], text="Kurousa-P - Senbonzakura", query={"aliases": ["千本桜"]})
        self.assertTrue(result.best.accepted)
        self.assertFalse(result.best.confident)

    def test_confirmed_artist_goes_before_an_unknown_one_at_equal_score(self):
        cover = row("IDOLCOVER01", "Idol", ["Someone Else"], 213)
        official = row("YOASOBI0001", "Idol", ["YOASOBI"], 213)
        result, _ = self.search([cover, official], text="idol yoasobi")
        self.assertEqual(ids(result.hits), ["YOASOBI0001", "IDOLCOVER01"])

    def test_only_topic_tracks_are_kept(self):
        mv = row("MUSICVIDEO1", "Senbonzakura", ["Kurousa-P"], 244, video_type="MUSIC_VIDEO_TYPE_OMV")
        result, _ = self.search([mv, ORIGINAL])
        self.assertEqual(ids(result.hits), ["ORIGINAL001"])
        self.assertEqual(result.best.badge, "Topic")

    def test_score_and_flags_in_dict(self):
        result, _ = self.search([ORIGINAL], query={"duration": 246})
        d = result.best.to_dict()
        self.assertEqual((d["accepted"], d["confident"], d["badge"], d["duration_diff"], d["position"]),
                         (True, True, "Topic", 2.0, 1))
        self.assertEqual(d["meta"]["video_id"], "ORIGINAL001")
        json.dumps(d)


class QueriesTest(unittest.TestCase):
    def test_stops_after_the_first_confident_answer(self):
        backend = FakeBackend({"Kurousa-P - Senbonzakura": [ORIGINAL]})
        result = sr.search_topic(backend, sr.build_query("Kurousa-P - Senbonzakura"))
        self.assertEqual(len(backend.calls), 1)
        self.assertEqual(backend.calls[0], ("Kurousa-P - Senbonzakura", "songs", sr.DEFAULT_LIMIT))
        self.assertEqual(result.queries_used, ["Kurousa-P - Senbonzakura"])

    def test_tries_the_next_text_and_merges(self):
        backend = FakeBackend({"Kurousa-P Senbonzakura": [COVER], "千本桜 Kurousa-P": [KANJI, COVER], "Senbonzakura": [ORIGINAL]})
        query = sr.build_query(title="Senbonzakura", artists=["Kurousa-P"], aliases=["千本桜"])
        result = sr.search_topic(backend, query)
        self.assertEqual([c[0] for c in backend.calls], ["Kurousa-P Senbonzakura", "千本桜 Kurousa-P", "Senbonzakura"])
        self.assertEqual(result.best.meta.video_id, "ORIGINAL001")
        self.assertEqual(ids(result.hits).count("COVER000001"), 1)
        self.assertEqual(result.best.query_text, "Senbonzakura")

    def test_max_queries(self):
        backend = FakeBackend({})
        query = sr.build_query(title="A Song", artists=["Someone"], aliases=["B", "C"])
        result = sr.search_topic(backend, query, max_queries=2)
        self.assertEqual(len(backend.calls), 2)
        self.assertEqual((result.hits, result.best), ([], None))

    def test_weak_first_answer_does_not_stop_the_search(self):
        weak = row("WEAK0000001", "Senbonzakura Remix Edit", ["Kurousa-P"], 244)
        backend = FakeBackend({"Kurousa-P - Senbonzakura": [weak], "Senbonzakura": [ORIGINAL]})
        result = sr.search_topic(backend, sr.build_query("Kurousa-P - Senbonzakura"))
        self.assertEqual(len(backend.calls), 2)
        self.assertEqual(result.best.meta.video_id, "ORIGINAL001")

    def test_one_failed_request_is_a_note(self):
        backend = FakeBackend({"Kurousa-P - Senbonzakura": YtmError("HTTP 500"), "Senbonzakura": [ORIGINAL]})
        result = sr.search_topic(backend, sr.build_query("Kurousa-P - Senbonzakura"))
        self.assertEqual(result.best.meta.video_id, "ORIGINAL001")
        self.assertEqual(len(result.notes), 1)
        self.assertIn("HTTP 500", result.notes[0])

    def test_every_request_failing_raises(self):
        backend = FakeBackend({t: YtmError("offline") for t in ("Kurousa-P - Senbonzakura", "Senbonzakura", "Kurousa-P Senbonzakura")})
        with self.assertRaises(YtmError):
            sr.search_topic(backend, sr.build_query("Kurousa-P - Senbonzakura"))

    def test_no_results_is_not_an_error(self):
        result = sr.search_topic(FakeBackend({}), sr.build_query("nothing like this"))
        self.assertEqual((result.hits, result.best, result.notes), ([], None, []))

    def test_rows_without_an_id_or_title_are_skipped(self):
        junk = [{"title": "no id", "videoType": "MUSIC_VIDEO_TYPE_ATV"}, {"videoId": "X", "videoType": "MUSIC_VIDEO_TYPE_ATV"}, "text"]
        result = sr.search_topic(FakeBackend({"x": junk + [ORIGINAL]}), sr.build_query("x"))
        self.assertEqual(ids(result.hits), ["ORIGINAL001"])


class CliTest(unittest.TestCase):
    def run_cli(self, *argv):
        from app.cli.main import main

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def record(self, folder, rows, text="Kurousa-P - Senbonzakura"):
        rec = RecordingBackend(FakeBackend({text: rows}), folder)
        sr.search_topic(rec, sr.build_query(text))

    def test_search_from_a_replay(self):
        with tempfile.TemporaryDirectory() as d:
            self.record(d, [COVER, ORIGINAL, OTHER_SONG])
            code, out, err = self.run_cli("search", "Kurousa-P - Senbonzakura", "--replay", d)
            self.assertEqual(code, 0, err)
            self.assertIn("1. 1.00 [Topic] ORIGINAL001", out)
            self.assertIn("2. ", out)
            self.assertNotIn("OTHERSONG01", out)
            self.assertIn("best: ORIGINAL001", out)
            self.assertIn("(confident)", out)
            code, out, _ = self.run_cli("search", "Kurousa-P - Senbonzakura", "--replay", d, "--all")
            self.assertIn("OTHERSONG01", out)
            self.assertIn("SKIP", out)
            self.assertIn("title too different", out)

    def test_json_output(self):
        with tempfile.TemporaryDirectory() as d:
            self.record(d, [ORIGINAL, OTHER_SONG])
            target = Path(d) / "hits.json"
            code, _, err = self.run_cli("search", "Kurousa-P - Senbonzakura", "--replay", d, "--json", str(target))
            self.assertEqual(code, 0, err)
            data = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(data["query"]["titles"], ["Senbonzakura"])
            self.assertEqual([h["meta"]["video_id"] for h in data["hits"]], ["ORIGINAL001", "OTHERSONG01"])
            self.assertEqual([h["accepted"] for h in data["hits"]], [True, False])

    def test_no_match_exits_with_2(self):
        with tempfile.TemporaryDirectory() as d:
            self.record(d, [OTHER_SONG])
            code, out, _ = self.run_cli("search", "Kurousa-P - Senbonzakura", "--replay", d)
            self.assertEqual(code, 2)
            self.assertIn("no result passed the threshold (1 rejected; --all shows them)", out)

    def test_missing_recording_is_an_error(self):
        with tempfile.TemporaryDirectory() as d:
            self.record(d, [ORIGINAL])
            code, _, err = self.run_cli("search", "something else entirely", "--replay", d)
            self.assertEqual(code, 1)
            self.assertIn("not recorded", err)

    def test_empty_search_and_empty_replay(self):
        code, _, err = self.run_cli("search")
        self.assertEqual(code, 1)
        self.assertIn("nothing to search", err)
        with tempfile.TemporaryDirectory() as d:
            code, _, err = self.run_cli("search", "x", "--replay", d)
            self.assertEqual(code, 1)
            self.assertIn("no recorded responses", err)

    def test_title_artist_and_alias_options(self):
        with tempfile.TemporaryDirectory() as d:
            query = sr.build_query(title="Senbonzakura", artists=["Kurousa-P", "WhiteFlame"], aliases=["千本桜"])
            rec = RecordingBackend(FakeBackend({"Kurousa-P Senbonzakura": [COVER], "千本桜 Kurousa-P": [KANJI]}), d)
            sr.search_topic(rec, query)
            code, out, err = self.run_cli("search", "--title", "Senbonzakura", "--artist", "Kurousa-P", "--artist", "WhiteFlame",
                                          "--alias", "千本桜", "--replay", d)
            self.assertEqual(code, 0, err)
            self.assertIn("best: KANJI000001", out)


OMV = "MUSIC_VIDEO_TYPE_OMV"
UGC = "MUSIC_VIDEO_TYPE_UGC"
MV_ROW = row("MV000000001", "Senbonzakura", ["Kurousa-P"], 246, "", OMV)
UPLOAD = row("UPLOAD00001", "Senbonzakura", ["Kurousa-P"], 246, "", UGC)
Q = "Kurousa-P - Senbonzakura"


class SplitBackend(FakeBackend):

    def search(self, query, filter=None, limit=10):
        self.calls.append((query, filter, limit))
        value = self.answers.get((query, filter), [])
        if isinstance(value, Exception):
            raise value
        return value


def split(songs=None, videos=None, text=Q):
    answers = {}
    if songs is not None:
        answers[(text, "songs")] = songs
    if videos is not None:
        answers[(text, "videos")] = videos
    return SplitBackend(answers)


class VideoSearchTest(unittest.TestCase):
    def test_official_video_goes_before_an_upload_of_equal_score(self):
        result = sr.search_videos(split(videos=[UPLOAD, MV_ROW]), sr.build_query(Q))
        self.assertEqual(ids(result.hits), ["MV000000001", "UPLOAD00001"])
        self.assertEqual([h.badge for h in result.hits], ["MV", "Other"])
        self.assertTrue(result.best.confident)

    def test_a_much_better_upload_still_beats_a_poor_video(self):
        poor = row("POORMV00001", "Senbonzakura Remix Edit Live", ["Kurousa-P"], 246, "", OMV)
        result = sr.search_videos(split(videos=[poor, UPLOAD]), sr.build_query(Q))
        self.assertEqual(result.hits[0].meta.video_id, "UPLOAD00001")

    def test_wrong_song_videos_are_rejected(self):
        other = row("OTHERVIDEO1", "Another Song", ["Kurousa-P"], 200, "", OMV)
        result = sr.search_videos(split(videos=[other]), sr.build_query(Q))
        self.assertIsNone(result.best)
        self.assertEqual(ids(result.hits), ["OTHERVIDEO1"])


class FindTrackTest(unittest.TestCase):
    def find(self, backend, **kw):
        return sr.find_track(backend, sr.build_query(Q), **kw)

    def test_confident_topic_track_means_no_video_search(self):
        backend = split(songs=[ORIGINAL], videos=[MV_ROW])
        found = self.find(backend)
        self.assertEqual(found.chosen.meta.video_id, "ORIGINAL001")
        self.assertIsNone(found.video)
        self.assertEqual({c[1] for c in backend.calls}, {"songs"})
        self.assertFalse(found.needs_confirmation)

    def test_no_topic_track_falls_back_to_the_music_video(self):
        found = self.find(split(songs=[OTHER_SONG], videos=[UPLOAD, MV_ROW]))
        self.assertEqual(found.chosen.meta.video_id, "MV000000001")
        self.assertEqual(found.chosen.badge, "MV")
        self.assertFalse(found.needs_confirmation)
        self.assertEqual(ids(found.hits)[:2], ["MV000000001", "UPLOAD00001"])
        self.assertEqual(ids(found.hits)[-1], "OTHERSONG01")

    def test_confident_video_beats_a_weak_topic_track(self):
        weak = row("WEAKTOPIC01", "Senbonzakura (Instrumental)", ["Kurousa-P"], 246)
        found = self.find(split(songs=[weak], videos=[MV_ROW]))
        self.assertTrue(found.topic.best.accepted and not found.topic.best.confident)
        self.assertEqual(found.chosen.meta.video_id, "MV000000001")

    def test_weak_topic_is_kept_when_the_videos_are_no_better(self):
        weak = row("WEAKTOPIC01", "Senbonzakura (Instrumental)", ["Kurousa-P"], 246)
        found = self.find(split(songs=[weak], videos=[row("WEAKVIDEO01", "Senbonzakura (Live)", ["Kurousa-P"], 246, "", OMV)]))
        self.assertEqual(found.chosen.meta.video_id, "WEAKTOPIC01")
        self.assertTrue(found.needs_confirmation)

    def test_nothing_found(self):
        found = self.find(split(songs=[], videos=[]))
        self.assertIsNone(found.chosen)
        self.assertTrue(found.needs_confirmation)

    def test_topic_only(self):
        backend = split(songs=[OTHER_SONG], videos=[MV_ROW])
        found = self.find(backend, use_videos=False)
        self.assertIsNone(found.chosen)
        self.assertEqual({c[1] for c in backend.calls}, {"songs"})

    def test_video_search_failure_is_a_note(self):
        backend = SplitBackend({(Q, "songs"): [OTHER_SONG]}
                               | {(t, "videos"): YtmError("HTTP 500") for t in ("Kurousa-P - Senbonzakura", "Senbonzakura", "Kurousa-P Senbonzakura")})
        found = self.find(backend)
        self.assertIsNone(found.chosen)
        self.assertTrue(any("video search failed" in n for n in found.notes))
        partial = self.find(split(songs=[OTHER_SONG], videos=YtmError("one request")))
        self.assertTrue(any("one request" in n for n in partial.video.notes))

    def test_topic_failure_still_lets_the_video_through(self):
        backend = SplitBackend({(t, "songs"): YtmError("down") for t in ("Kurousa-P - Senbonzakura", "Senbonzakura", "Kurousa-P Senbonzakura")}
                               | {(Q, "videos"): [MV_ROW]})
        found = self.find(backend)
        self.assertEqual(found.chosen.meta.video_id, "MV000000001")
        self.assertTrue(any("Topic search failed" in n for n in found.notes))

    def test_everything_failing_raises(self):
        down = {(t, f): YtmError("down") for t in ("Kurousa-P - Senbonzakura", "Senbonzakura", "Kurousa-P Senbonzakura")
                for f in ("songs", "videos")}
        with self.assertRaises(YtmError):
            self.find(SplitBackend(down))
        with self.assertRaises(YtmError):
            self.find(SplitBackend(down), use_videos=False)

    def test_override_by_number_and_by_id(self):
        found = self.find(split(songs=[OTHER_SONG], videos=[UPLOAD, MV_ROW]))
        hit = found.pick(2)
        self.assertEqual(hit.meta.video_id, "UPLOAD00001")
        self.assertTrue(found.overridden)
        self.assertIs(found.chosen, hit)
        self.assertFalse(found.needs_confirmation)
        found.pick("MV000000001")
        self.assertEqual(found.chosen.meta.video_id, "MV000000001")
        found.pick("OTHERSONG01")
        self.assertEqual(found.chosen.badge, "Topic")
        self.assertEqual(found.automatic.meta.video_id, "MV000000001")

    def test_override_with_an_unknown_reference(self):
        found = self.find(split(songs=[ORIGINAL]))
        for ref in (0, 9, "NOTINTHELIST"):
            with self.assertRaises(KeyError):
                found.pick(ref)
        self.assertFalse(found.overridden)


class FindCliTest(CliTest):
    def record(self, folder, songs, videos=None, text=Q):
        rec = RecordingBackend(split(songs=songs, videos=videos, text=text), folder)
        sr.find_track(rec, sr.build_query(text))

    def test_fallback_pick_and_json(self):
        with tempfile.TemporaryDirectory() as d:
            self.record(d, [OTHER_SONG], [UPLOAD, MV_ROW])
            code, out, err = self.run_cli("search", Q, "--replay", d)
            self.assertEqual(code, 0, err)
            self.assertIn("*1. ", out)
            self.assertIn("[MV] MV000000001", out)
            self.assertIn("[Other] UPLOAD00001", out)
            self.assertIn("best: MV000000001  [MV]", out)
            self.assertIn("(confident)", out)
            code, out, _ = self.run_cli("search", Q, "--replay", d, "--pick", "UPLOAD00001")
            self.assertIn("(your pick)", out)
            self.assertIn("*2. ", out)
            target = Path(d) / "hits.json"
            self.run_cli("search", Q, "--replay", d, "--pick", "2", "--json", str(target))
            data = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual((data["chosen"], data["overridden"], data["needs_confirmation"]), ("UPLOAD00001", True, False))
            self.assertEqual(data["hits"][0]["badge"], "MV")
            code, _, err = self.run_cli("search", Q, "--replay", d, "--pick", "99")
            self.assertEqual(code, 1)
            self.assertIn("no result number 99", err)

    def test_topic_only_flag(self):
        with tempfile.TemporaryDirectory() as d:
            self.record(d, [OTHER_SONG], [MV_ROW])
            code, out, _ = self.run_cli("search", Q, "--replay", d, "--topic-only")
            self.assertEqual(code, 2)
            self.assertNotIn("MV000000001", out)

    def test_video_search_is_skipped_for_a_confident_topic_track(self):
        with tempfile.TemporaryDirectory() as d:
            self.record(d, [ORIGINAL])
            code, out, err = self.run_cli("search", Q, "--replay", d)
            self.assertEqual(code, 0, err)
            self.assertIn("video: not searched", out)


if __name__ == "__main__":
    unittest.main()
