import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from app.core.meta import ytm
from app.core.meta.ytm import (RecordingBackend, ReplayBackend, YtmError, apply_album, parse_duration, parse_search_song,
                               parse_song, parse_watch_track, parse_year, search_songs, source_kind, track_details)

THUMBS = [{"url": "https://x.test/small", "width": 60, "height": 60}, {"url": "https://x.test/big", "width": 544, "height": 544}]
SEARCH_ROW = {"resultType": "song", "videoId": "AAAAAAAAAAA", "title": "MTMTM", "artists": [{"name": "TAK", "id": "UC1"}],
              "album": {"name": "MTMTM - Single", "id": "MPREb_1"}, "duration": "3:05", "duration_seconds": 185, "year": None,
              "videoType": "MUSIC_VIDEO_TYPE_ATV", "thumbnails": THUMBS}
WATCH = {"tracks": [{"videoId": "AAAAAAAAAAA", "title": "MTMTM", "artists": [{"name": "TAK", "id": "UC1"}],
                     "album": {"name": "MTMTM - Single", "id": "MPREb_1"}, "length": "3:05", "videoType": "MUSIC_VIDEO_TYPE_ATV",
                     "year": "2025", "thumbnail": THUMBS}]}
SONG = {"videoDetails": {"videoId": "AAAAAAAAAAA", "title": "MTMTM", "lengthSeconds": "185", "author": "TAK - Topic",
                         "musicVideoType": "MUSIC_VIDEO_TYPE_ATV", "thumbnail": {"thumbnails": THUMBS}}}
ALBUM = {"title": "MTMTM - Single", "type": "Single", "year": "2025", "trackCount": 2, "artists": [{"name": "TAK", "id": "UC1"}],
         "tracks": [{"videoId": "BBBBBBBBBBB", "title": "Other", "trackNumber": 1},
                    {"videoId": "AAAAAAAAAAA", "title": "MTMTM", "trackNumber": 2}]}


class Fake:
    def __init__(self, **answers):
        self.answers, self.calls = answers, []

    def _go(self, key, *args):
        self.calls.append((key, *args))
        value = self.answers.get(key)
        if isinstance(value, Exception):
            raise value
        if value is None:
            raise YtmError(f"{key}: no answer")
        return value

    def search(self, query, filter=None, limit=10):
        return self._go("search", query, filter)

    def get_song(self, video_id):
        return self._go("song")

    def get_watch_playlist(self, video_id, limit=1):
        return self._go("watch")

    def get_album(self, browse_id):
        return self._go("album", browse_id)


class ParseTest(unittest.TestCase):
    def test_helpers(self):
        self.assertEqual([parse_duration(x) for x in ("3:05", "1:02:03", 185, "185", "", None, "x")], [185.0, 3723.0, 185.0, 185.0, None, None, None])
        self.assertEqual((parse_year("2025"), parse_year("Single • 2024"), parse_year(None), parse_year("abc")), (2025, 2024, None, None))
        self.assertEqual([source_kind(x) for x in ("MUSIC_VIDEO_TYPE_ATV", "MUSIC_VIDEO_TYPE_OMV", "MUSIC_VIDEO_TYPE_UGC", None, "?")],
                         ["topic", "mv", "other", "other", "other"])

    def test_video_id_from_links(self):
        for text in ("AAAAAAAAAAA", "https://music.youtube.com/watch?v=AAAAAAAAAAA&list=PLx", "https://youtu.be/AAAAAAAAAAA?t=3",
                     "https://www.youtube.com/shorts/AAAAAAAAAAA", " AAAAAAAAAAA "):
            self.assertEqual(ytm.video_id_from(text), "AAAAAAAAAAA", text)

    def test_search_row(self):
        m = parse_search_song(SEARCH_ROW)
        self.assertEqual((m.title, m.artists, m.album, m.album_id, m.duration, m.source_kind), ("MTMTM", ["TAK"], "MTMTM - Single", "MPREb_1", 185.0, "topic"))
        self.assertEqual(m.cover_url, "https://x.test/big")
        self.assertIsNone(parse_search_song({"title": "no id"}))
        self.assertIsNone(parse_search_song({"videoId": "x"}))

    def test_video_row_without_album(self):
        m = parse_search_song({"videoId": "V", "title": "T", "artists": [{"name": "A"}], "album": None, "videoType": "MUSIC_VIDEO_TYPE_OMV", "duration": "4:00"})
        self.assertEqual((m.album, m.album_id, m.source_kind, m.duration), (None, None, "mv", 240.0))

    def test_watch_and_song(self):
        w = parse_watch_track(WATCH["tracks"][0])
        self.assertEqual((w.year, w.album_id, w.duration), (2025, "MPREb_1", 185.0))
        s = parse_song(SONG)
        self.assertEqual((s.source_kind, s.duration, s.artists), ("topic", 185.0, ["TAK - Topic"]))
        self.assertIsNone(parse_song({}))

    def test_album_fills_track_and_year(self):
        m = apply_album(parse_watch_track(WATCH["tracks"][0]), ALBUM)
        self.assertEqual((m.album, m.track_no, m.track_total, m.year, m.album_type, m.album_artist), ("MTMTM - Single", 2, 2, 2025, "Single", "TAK"))

    def test_album_track_matched_by_title_when_ids_differ(self):
        album = {"title": "A", "tracks": [{"videoId": "Z1", "title": "MTMTM", "trackNumber": 3}, {"videoId": "Z2", "title": "Other", "trackNumber": 1}]}
        self.assertEqual(apply_album(parse_watch_track(WATCH["tracks"][0]), album).track_no, 3)

    def test_empty_album_changes_nothing(self):
        m = parse_watch_track(WATCH["tracks"][0])
        self.assertEqual(apply_album(m, {}).album, "MTMTM - Single")


class OperationsTest(unittest.TestCase):
    def test_search_songs(self):
        fake = Fake(search=[SEARCH_ROW, {"junk": 1}, "x"])
        rows = search_songs(fake, "TAK MTMTM")
        self.assertEqual([r.video_id for r in rows], ["AAAAAAAAAAA"])
        self.assertEqual(fake.calls[0][2], "songs")
        search_songs(fake, "q", kind="videos")
        self.assertEqual(fake.calls[1][2], "videos")

    def test_songs_filter_without_video_type_is_a_topic_track(self):
        row = dict(SEARCH_ROW)
        del row["videoType"]
        self.assertEqual(search_songs(Fake(search=[row]), "q")[0].source_kind, "topic")

    def test_full_details(self):
        meta, notes = track_details(Fake(watch=WATCH, song=SONG, album=ALBUM), "AAAAAAAAAAA")
        self.assertEqual((meta.title, meta.artists, meta.album, meta.track_no, meta.track_total, meta.year, meta.source_kind),
                         ("MTMTM", ["TAK"], "MTMTM - Single", 2, 2, 2025, "topic"))
        self.assertEqual(notes, [])

    def test_album_failure_is_skipped_and_reported(self):
        meta, notes = track_details(Fake(watch=WATCH, song=SONG, album=YtmError("down")), "AAAAAAAAAAA")
        self.assertEqual((meta.album, meta.track_no), ("MTMTM - Single", None))
        self.assertTrue(any(n.startswith("album:") for n in notes))

    def test_watch_failure_falls_back_to_song(self):
        meta, notes = track_details(Fake(watch=YtmError("boom"), song=SONG), "AAAAAAAAAAA")
        self.assertEqual((meta.title, meta.source_kind), ("MTMTM", "topic"))
        self.assertTrue(any("watch playlist" in n for n in notes))
        self.assertTrue(any("no album" in n for n in notes))

    def test_everything_fails(self):
        meta, notes = track_details(Fake(), "x")
        self.assertIsNone(meta)
        self.assertEqual(len(notes), 2)

    def test_music_video_keeps_its_type(self):
        song = json.loads(json.dumps(SONG))
        song["videoDetails"]["musicVideoType"] = "MUSIC_VIDEO_TYPE_OMV"
        watch = {"tracks": [{"videoId": "AAAAAAAAAAA", "title": "T", "artists": [{"name": "A"}], "length": "3:00"}]}
        meta, _ = track_details(Fake(watch=watch, song=song), "AAAAAAAAAAA")
        self.assertEqual(meta.source_kind, "mv")


class RecordReplayTest(unittest.TestCase):
    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as d:
            rec = RecordingBackend(Fake(search=[SEARCH_ROW], watch=WATCH, song=SONG, album=ALBUM), d)
            first, _ = track_details(rec, "AAAAAAAAAAA")
            rows = search_songs(rec, "TAK MTMTM")
            self.assertEqual(len(list(Path(d).glob("*.json"))), 4)
            rep = ReplayBackend(d)
            self.assertEqual(len(rep), 4)
            again, notes = track_details(rep, "AAAAAAAAAAA")
            self.assertEqual(again.to_dict(), first.to_dict())
            self.assertEqual(search_songs(rep, "TAK MTMTM")[0].to_dict(), rows[0].to_dict())
            self.assertEqual(rep.misses, [])

    def test_unrecorded_call_is_a_miss(self):
        with tempfile.TemporaryDirectory() as d:
            rep = ReplayBackend(d)
            with self.assertRaises(YtmError):
                rep.get_song("nope")
            self.assertEqual(len(rep.misses), 1)

    def test_errors_are_recorded_too(self):
        with tempfile.TemporaryDirectory() as d:
            rec = RecordingBackend(Fake(song=YtmError("HTTP 400")), d)
            with self.assertRaises(YtmError):
                rec.get_song("x")
            with self.assertRaisesRegex(YtmError, "HTTP 400"):
                ReplayBackend(d).get_song("x")

    def test_real_backend_without_the_package(self):
        import sys
        saved = sys.modules.get("ytmusicapi")
        sys.modules["ytmusicapi"] = None
        try:
            with self.assertRaisesRegex(YtmError, "pip install ytmusicapi"):
                ytm.RealBackend().search("x")
        finally:
            if saved is None:
                sys.modules.pop("ytmusicapi", None)
            else:
                sys.modules["ytmusicapi"] = saved


class CliTest(unittest.TestCase):
    def run_cli(self, *argv):
        from app.cli.main import main

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_info_and_search_from_a_replay(self):
        with tempfile.TemporaryDirectory() as d:
            rec = RecordingBackend(Fake(search=[SEARCH_ROW], watch=WATCH, song=SONG, album=ALBUM), d)
            track_details(rec, "AAAAAAAAAAA")
            search_songs(rec, "TAK MTMTM")
            code, out, _ = self.run_cli("ytm", "info", "https://music.youtube.com/watch?v=AAAAAAAAAAA", "--replay", d)
            self.assertEqual(code, 0)
            for text in ("[topic]", "MTMTM", "track: 2/2", "year: 2025", "type: Single"):
                self.assertIn(text, out)
            code, out, _ = self.run_cli("ytm", "search", "TAK MTMTM", "--limit", "10", "--replay", d)
            self.assertEqual(code, 0)
            self.assertIn("AAAAAAAAAAA", out)
            code, _, err = self.run_cli("ytm", "info", "ZZZZZZZZZZZ", "--replay", d)
            self.assertEqual(code, 1)

    def test_empty_replay_folder(self):
        with tempfile.TemporaryDirectory() as d:
            code, _, err = self.run_cli("ytm", "info", "x", "--replay", d)
            self.assertEqual(code, 1)
            self.assertIn("no recorded responses", err)
