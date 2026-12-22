import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from app.core.meta import resolve as rs
from app.core.meta import search as sr
from app.core.meta.ytm import RecordingBackend, YtmError
from tests.test_search import row

OMV = "MUSIC_VIDEO_TYPE_OMV"
UGC = "MUSIC_VIDEO_TYPE_UGC"
ATV = "MUSIC_VIDEO_TYPE_ATV"
MV_ID, UP_ID, TOPIC_ID = "MVIDEO00001", "UPLOAD00001", "ORIGINAL001"


class VideoBackend:

    def __init__(self, tracks=(), searches=None, albums=None):
        self.tracks = {t["videoId"]: t for t in tracks}
        self.searches = searches or {}
        self.albums = albums or {}
        self.calls = []

    def search(self, query, filter=None, limit=10):
        self.calls.append(("search", query, filter))
        value = self.searches.get((query, filter), [])
        if isinstance(value, Exception):
            raise value
        return value

    def get_watch_playlist(self, video_id, limit=1):
        self.calls.append(("watch", video_id))
        if video_id not in self.tracks:
            raise YtmError(f"no video {video_id}")
        return {"tracks": [self.tracks[video_id]]}

    def get_song(self, video_id):
        self.calls.append(("song", video_id))
        t = self.tracks.get(video_id)
        if t is None:
            raise YtmError(f"no video {video_id}")
        secs = t.get("length")
        return {"videoDetails": {"videoId": video_id, "title": t["title"], "lengthSeconds": str(secs), "author": t["artists"][0]["name"],
                                 "musicVideoType": t["videoType"]}}

    def get_album(self, browse_id):
        self.calls.append(("album", browse_id))
        if browse_id not in self.albums:
            raise YtmError("no album")
        return self.albums[browse_id]

    @property
    def searched(self):
        return [c for c in self.calls if c[0] == "search"]


def track(vid, title, artist, seconds, video_type, album=None):
    return {"videoId": vid, "title": title, "artists": [{"name": artist, "id": "UC" + artist}], "length": seconds, "videoType": video_type,
            "album": {"name": album, "id": "MPREb_" + vid} if album else None}


ALBUM = {"title": "Senbonzakura - Single", "type": "Single", "year": "2011", "trackCount": 1, "artists": [{"name": "Kurousa-P"}],
         "tracks": [{"videoId": TOPIC_ID, "title": "Senbonzakura", "trackNumber": 1}]}
TOPIC_TRACK = track(TOPIC_ID, "Senbonzakura", "Kurousa-P", 244, ATV, "Senbonzakura - Single")


def backend(video, topic_rows, *, query="Kurousa-P Senbonzakura", extra=()):
    return VideoBackend([video, TOPIC_TRACK, *extra], {(query, "songs"): topic_rows}, {"MPREb_" + TOPIC_ID: ALBUM})


class ResolveTest(unittest.TestCase):
    def test_official_video_is_replaced_by_its_topic_track(self):
        b = backend(track(MV_ID, "Senbonzakura", "Kurousa-P", 246, OMV), [row(TOPIC_ID, "Senbonzakura", ["Kurousa-P"], 244, "Senbonzakura - Single")])
        res = rs.resolve_video(b, f"https://www.youtube.com/watch?v={MV_ID}")
        self.assertTrue(res.switched)
        self.assertEqual((res.final.video_id, res.badge, res.final.source_kind), (TOPIC_ID, "Topic", "topic"))
        self.assertEqual((res.final.album, res.final.track_no, res.final.year), ("Senbonzakura - Single", 1, 2011))
        self.assertEqual(res.original.video_id, MV_ID)
        self.assertFalse(res.needs_confirmation)
        self.assertIn("music video", res.reason)
        self.assertEqual(res.video_id, MV_ID)

    def test_any_link_form_and_a_bare_id(self):
        for ref in (f"https://music.youtube.com/watch?v={MV_ID}&list=RD{MV_ID}", f"https://youtu.be/{MV_ID}?t=5", MV_ID):
            b = backend(track(MV_ID, "Senbonzakura", "Kurousa-P", 246, OMV), [row(TOPIC_ID, "Senbonzakura", ["Kurousa-P"], 244)])
            self.assertTrue(rs.resolve_video(b, ref).switched, ref)

    def test_a_topic_link_is_left_alone(self):
        b = VideoBackend([TOPIC_TRACK], albums={"MPREb_" + TOPIC_ID: ALBUM})
        res = rs.resolve_video(b, TOPIC_ID)
        self.assertEqual((res.switched, res.final.video_id, res.reason), (False, TOPIC_ID, "already a Topic track"))
        self.assertEqual(b.searched, [])

    def test_prefer_topic_off_keeps_the_video_without_searching(self):
        b = backend(track(MV_ID, "Senbonzakura", "Kurousa-P", 246, OMV), [row(TOPIC_ID, "Senbonzakura", ["Kurousa-P"], 244)])
        res = rs.resolve_video(b, MV_ID, prefer_topic=False)
        self.assertEqual((res.switched, res.final.video_id, res.badge), (False, MV_ID, "MV"))
        self.assertEqual(b.searched, [])
        self.assertIn("prefer Topic is off", res.reason)

    def test_no_topic_track_keeps_the_video(self):
        res = rs.resolve_video(backend(track(MV_ID, "Senbonzakura", "Kurousa-P", 246, OMV), []), MV_ID)
        self.assertEqual((res.switched, res.final.video_id, res.needs_confirmation, res.topic), (False, MV_ID, False, None))
        self.assertIn("no Topic track matches", res.reason)

    def test_a_cover_with_the_same_title_is_not_used(self):
        cover = row("COVER000001", "Senbonzakura", ["Some Cover Band"], 246)
        res = rs.resolve_video(backend(track(MV_ID, "Senbonzakura", "Kurousa-P", 246, OMV), [cover]), MV_ID)
        self.assertFalse(res.switched)
        self.assertTrue(res.needs_confirmation)
        self.assertEqual(res.topic.meta.video_id, "COVER000001")
        self.assertIn("artist could not be confirmed", res.reason)

    def test_a_topic_track_of_another_length_is_not_used(self):
        long = row(TOPIC_ID, "Senbonzakura", ["Kurousa-P"], 262)
        res = rs.resolve_video(backend(track(MV_ID, "Senbonzakura", "Kurousa-P", 246, OMV), [long]), MV_ID)
        self.assertFalse(res.switched)
        self.assertTrue(res.needs_confirmation)
        self.assertEqual(res.topic.duration_diff, 16)

    def test_a_music_video_with_an_intro_still_matches(self):
        res = rs.resolve_video(backend(track(MV_ID, "Senbonzakura", "Kurousa-P", 255, OMV), [row(TOPIC_ID, "Senbonzakura", ["Kurousa-P"], 244)]), MV_ID)
        self.assertTrue(res.switched)

    def test_an_upload_without_an_artist_needs_an_exact_length(self):
        rows = [row(TOPIC_ID, "Senbonzakura", ["Kurousa-P"], 244)]
        close = rs.resolve_video(backend(track(UP_ID, "Senbonzakura", "Random Channel", 245, UGC), rows, query="Senbonzakura"), UP_ID)
        self.assertTrue(close.switched)
        self.assertIn("upload", close.reason)
        off = rs.resolve_video(backend(track(UP_ID, "Senbonzakura", "Random Channel", 251, UGC), rows, query="Senbonzakura"), UP_ID)
        self.assertFalse(off.switched)
        self.assertTrue(off.needs_confirmation)
        self.assertIn("length must match exactly", off.reason)

    def test_an_uploads_channel_is_not_taken_for_the_artist(self):
        q, _, _ = rs.query_for(track_meta(UP_ID, "Senbonzakura", "Random Channel", 245, "other"))
        self.assertEqual((q.artists, q.artist_expected), ([], False))
        q, _, _ = rs.query_for(track_meta(UP_ID, "Kurousa-P - Senbonzakura", "Random Channel", 245, "other"))
        self.assertEqual((q.titles[0], q.artists, q.artist_expected), ("Senbonzakura", ["Kurousa-P"], True))
        q, _, _ = rs.query_for(track_meta(MV_ID, "Senbonzakura", "Kurousa-P", 246, "mv"))
        self.assertEqual((q.artists, q.artist_expected, q.duration), (["Kurousa-P"], True, 246))

    def test_credits_from_the_video_title_are_carried_over(self):
        video = track(MV_ID, "【初音ミク】Senbonzakura / Kurousa-P", "Kurousa-P", 246, OMV)
        b = backend(video, [row(TOPIC_ID, "Senbonzakura", ["Kurousa-P"], 244)], query="Kurousa-P Senbonzakura")
        res = rs.resolve_video(b, MV_ID)
        self.assertTrue(res.switched)
        self.assertEqual((res.final.producers, res.final.vocalists), (["Kurousa-P"], ["初音ミク"]))
        self.assertEqual(res.final.artists, ["Kurousa-P"])

    def test_search_failure_keeps_the_video_with_a_note(self):
        b = backend(track(MV_ID, "Senbonzakura", "Kurousa-P", 246, OMV), YtmError("HTTP 500"))
        b.searches = {(t, "songs"): YtmError("HTTP 500") for t in ("Kurousa-P Senbonzakura", "Senbonzakura")}
        res = rs.resolve_video(b, MV_ID)
        self.assertEqual((res.switched, res.final.video_id), (False, MV_ID))
        self.assertTrue(any("Topic search failed" in n for n in res.notes))

    def test_topic_details_failing_falls_back_to_the_search_row(self):
        b = backend(track(MV_ID, "Senbonzakura", "Kurousa-P", 246, OMV), [row(TOPIC_ID, "Senbonzakura", ["Kurousa-P"], 244, "Senbonzakura - Single")])
        del b.tracks[TOPIC_ID]
        res = rs.resolve_video(b, MV_ID)
        self.assertTrue(res.switched)
        self.assertEqual((res.final.video_id, res.final.album), (TOPIC_ID, "Senbonzakura - Single"))

    def test_unknown_video_and_bad_input(self):
        with self.assertRaises(YtmError):
            rs.resolve_video(VideoBackend(), "ZZZZZZZZZZz")
        for text in ("Kurousa-P - Senbonzakura", "https://www.youtube.com/playlist?list=PLabcdefghijklmnop", "https://example.com/x"):
            with self.assertRaises(ValueError):
                rs.resolve_video(VideoBackend(), text)

    def test_override_candidate_and_back(self):
        cover = row("COVER000001", "Senbonzakura", ["Some Cover Band"], 246)
        official = row(TOPIC_ID, "Senbonzakura", ["Kurousa-P"], 262)
        b = backend(track(MV_ID, "Senbonzakura", "Kurousa-P", 246, OMV), [official, cover], extra=[track("COVER000001", "Senbonzakura", "Some Cover Band", 246, ATV)])
        res = rs.resolve_video(b, MV_ID)
        self.assertFalse(res.switched)
        self.assertEqual([h.meta.video_id for h in [res.topic, *res.alternatives]], [TOPIC_ID, "COVER000001"])
        rs.use_candidate(b, res, 1)
        self.assertEqual((res.switched, res.final.video_id, res.needs_confirmation), (True, TOPIC_ID, False))
        self.assertEqual(res.final.album, "Senbonzakura - Single")
        self.assertIn("chosen by the user", res.reason)
        rs.use_candidate(b, res, "COVER000001")
        self.assertEqual(res.final.video_id, "COVER000001")
        rs.keep_original(res)
        self.assertEqual((res.switched, res.final.video_id), (False, MV_ID))
        for ref in (0, 5, "NOPE"):
            with self.assertRaises(KeyError):
                rs.use_candidate(b, res, ref)

    def test_to_dict_is_json(self):
        b = backend(track(MV_ID, "Senbonzakura", "Kurousa-P", 246, OMV), [row(TOPIC_ID, "Senbonzakura", ["Kurousa-P"], 244)])
        d = rs.resolve_video(b, MV_ID).to_dict()
        json.dumps(d)
        self.assertEqual((d["badge"], d["switched"], d["final"]["video_id"], d["original"]["video_id"]), ("Topic", True, TOPIC_ID, MV_ID))

    def test_safe_to_switch_reasons(self):
        q = sr.build_query(title="Senbonzakura", artists=["Kurousa-P"], duration=246)
        rejected = sr.search_topic(VideoBackend(searches={("Kurousa-P Senbonzakura", "songs"): [row("OTHERSONG01", "Another Song", ["Kurousa-P"], 200)]}), q)
        ok, why = rs.safe_to_switch(q, rejected.hits[0])
        self.assertFalse(ok)
        self.assertIn("title too different", why)


def track_meta(vid, title, artist, seconds, kind):
    from app.core.models import TrackMeta

    return TrackMeta(title=title, artists=[artist], duration=float(seconds), video_id=vid, source_kind=kind)


class CliTest(unittest.TestCase):
    def run_cli(self, *argv):
        from app.cli.main import main

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def record(self, folder, video, rows):
        rec = RecordingBackend(backend(video, rows), folder)
        rs.resolve_video(rec, video["videoId"], prefer_topic=True)
        rs.resolve_video(rec, video["videoId"], prefer_topic=True)

    def test_resolve_from_a_replay(self):
        with tempfile.TemporaryDirectory() as d:
            self.record(d, track(MV_ID, "Senbonzakura", "Kurousa-P", 246, OMV), [row(TOPIC_ID, "Senbonzakura", ["Kurousa-P"], 244, "Senbonzakura - Single")])
            target = Path(d) / "resolved.json"
            code, out, err = self.run_cli("resolve", f"https://youtu.be/{MV_ID}", "--replay", d, "--prefer-topic", "--json", str(target))
            self.assertEqual(code, 0, err)
            self.assertIn(f"asked:  {MV_ID}  [mv]", out)
            self.assertIn(f"result: {TOPIC_ID}  [Topic]", out)
            self.assertIn("album: Senbonzakura - Single", out)
            self.assertIn("candidate 1:", out)
            data = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual((data["switched"], data["final"]["video_id"], data["badge"]), (True, TOPIC_ID, "Topic"))

    def test_keep_video_and_pick(self):
        with tempfile.TemporaryDirectory() as d:
            self.record(d, track(MV_ID, "Senbonzakura", "Kurousa-P", 246, OMV), [row(TOPIC_ID, "Senbonzakura", ["Kurousa-P"], 244, "Senbonzakura - Single")])
            code, out, _ = self.run_cli("resolve", MV_ID, "--replay", d, "--keep-video")
            self.assertEqual(code, 0)
            self.assertIn(f"result: {MV_ID}  [MV]", out)
            self.assertIn("prefer Topic: off", out)
            code, out, _ = self.run_cli("resolve", MV_ID, "--replay", d, "--prefer-topic", "--pick", "video")
            self.assertIn("kept by the user", out)
            code, _, err = self.run_cli("resolve", MV_ID, "--replay", d, "--prefer-topic", "--pick", "9")
            self.assertEqual(code, 1)
            self.assertIn("no candidate number 9", err)

    def test_errors(self):
        code, _, err = self.run_cli("resolve", "Kurousa-P - Senbonzakura")
        self.assertEqual(code, 1)
        self.assertIn("not a video link", err)
        with tempfile.TemporaryDirectory() as d:
            code, _, err = self.run_cli("resolve", MV_ID, "--replay", d)
            self.assertEqual(code, 1)
            self.assertIn("no recorded responses", err)


if __name__ == "__main__":
    unittest.main()
