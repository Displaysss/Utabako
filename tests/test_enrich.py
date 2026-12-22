import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from app.core.http import HttpClient, HttpError, RawResponse, RecordingTransport, TransportError
from app.core.meta import enrich as en
from app.core.meta.enrich import AlbumCandidate as AC
from app.core.models import TrackMeta
from tests.helpers import TempHome

VOCADB_ITEM = {
    "id": 77, "name": "MTMTM", "defaultName": "MTMTM", "artistString": "TAK feat. Hatsune Miku", "lengthSeconds": 185,
    "publishDate": "2024-05-01T00:00:00Z", "songType": "Original",
    "names": [{"language": "Japanese", "value": "MTMTM"}],
    "artists": [{"categories": "Producer", "artist": {"name": "TAK", "additionalNames": ""}},
                {"categories": "Vocalist", "artist": {"name": "Hatsune Miku", "additionalNames": ""}}],
    "albums": [
        {"id": 1, "name": "MTMTM", "discType": "Single", "releaseDate": {"year": 2024}, "artistString": "TAK"},
        {"id": 2, "name": "Vocaloid Best Hits 2025", "discType": "Compilation", "releaseDate": {"year": 2025}, "artistString": "Various artists"},
    ],
}
MB = {"recordings": [{"id": "rec-1", "title": "MTMTM", "length": 185000, "artist-credit": [{"name": "TAK"}], "releases": [
    {"id": "rel-1", "title": "MTMTM", "status": "Official", "date": "2024-05-01", "artist-credit": [{"name": "TAK"}],
     "release-group": {"primary-type": "Single", "secondary-types": []},
     "media": [{"position": 1, "track-count": 1, "track": [{"number": "1"}]}]},
    {"id": "rel-2", "title": "Vocaloid Best Hits 2025", "status": "Official", "date": "2025-01-10",
     "release-group": {"primary-type": "Album", "secondary-types": ["Compilation"]},
     "media": [{"position": 1, "track-count": 20, "track": [{"number": "7"}]}]},
    {"id": "rel-3", "title": "MTMTM (bootleg)", "status": "Bootleg", "date": "2023-01-01", "release-group": {"primary-type": "Album"}},
]}]}
ITUNES = {"resultCount": 2, "results": [
    {"wrapperType": "track", "trackId": 5, "trackName": "MTMTM", "artistName": "TAK", "collectionName": "MTMTM - Single",
     "collectionArtistName": "TAK", "collectionId": 99, "trackNumber": 1, "trackCount": 1, "releaseDate": "2024-05-01T07:00:00Z",
     "trackTimeMillis": 185000, "artworkUrl100": "https://x.test/img/100x100bb.jpg"},
    {"wrapperType": "track", "trackId": 6, "trackName": "Unrelated", "artistName": "Other", "collectionName": "Nope", "trackTimeMillis": 100000},
]}


class FakeNet:
    def __init__(self, vocadb=None, mb=None, itunes=None, fail=()):
        self.data = {"vocadb.net": vocadb, "musicbrainz.org": mb, "itunes.apple.com": itunes}
        self.fail, self.calls = set(fail), []

    def send(self, method, url, params, headers, timeout):
        host = url.split("/")[2]
        self.calls.append((host, dict(params or {})))
        if host in self.fail:
            raise TransportError("down")
        body = self.data.get(host)
        if body is None:
            return RawResponse(404, {}, "")
        return RawResponse(200, {}, json.dumps(body))

    def close(self):
        pass


def client(net):
    return HttpClient(transport=net, intervals={}, retries=0)


def full_net(**kw):
    base = dict(vocadb={"items": [VOCADB_ITEM], "totalCount": 1}, mb=MB, itunes=ITUNES)
    base.update(kw)
    return FakeNet(**base)


def compilation_meta():
    return TrackMeta(title="MTMTM", artists=["TAK"], album="Vocaloid Best Hits 2025", album_id="MPREb_comp", album_type="Album",
                     year=2025, track_no=7, track_total=20, duration=185.0, video_id="AAAAAAAAAAA", source_kind="topic",
                     album_artist="Various Artists")


class KindsTest(unittest.TestCase):
    def test_compilation_detection(self):
        for name, artist in (("Vocaloid Best Hits 2025", ""), ("TAKのベスト", ""), ("Greatest Hits", ""), ("Anything", "Various Artists"),
                             ("Project Collection Vol.1", "")):
            self.assertTrue(en.looks_like_compilation(name, artist), name)
        for name in ("MTMTM - Single", "Best Friend", "Senbonzakura", "Hits and Misses of Tomorrow"):
            self.assertEqual(en.looks_like_compilation(name), name.startswith("Hits and"), name)

    def test_album_key_ignores_single_suffix(self):
        self.assertEqual(en.album_key("MTMTM - Single"), en.album_key("MTMTM"))
        self.assertEqual(en.album_key("MTMTM (Single)"), en.album_key("mtmtm"))
        self.assertNotEqual(en.album_key("MTMTM 2"), en.album_key("MTMTM"))

    def test_kind_from_name(self):
        self.assertEqual(en.kind_from_name("X - Single"), "single")
        self.assertEqual(en.kind_from_name("X - EP"), "ep")
        self.assertEqual(en.kind_from_name("X", "Compilation"), "compilation")
        self.assertEqual(en.kind_from_name("X", "Album"), "album")
        self.assertEqual(en.kind_from_name("X", "Fanmade"), "other")


class ChooseTest(unittest.TestCase):
    def test_non_compilation_ytm_album_is_kept(self):
        cur = AC("MTMTM - Single", "ytm", "single", None, 1, 1)
        got = en.choose_album(cur, [AC("MTMTM", "vocadb", "single", 2024), AC("Other", "itunes", "album", 2020)], "MTMTM")
        self.assertIs(got.album, cur)
        self.assertEqual(cur.year, 2024)

    def test_compilation_is_replaced_by_the_earliest_original(self):
        cur = AC("Best Hits", "ytm", "compilation", 2025, 7, 20)
        got = en.choose_album(cur, [AC("Album Two", "musicbrainz", "album", 2024), AC("MTMTM - Single", "itunes", "single", 2023, 1, 1),
                                    AC("MTMTM", "vocadb", "single", 2023)], "MTMTM")
        self.assertEqual((got.name, got.album.track_no), ("MTMTM - Single", 1))
        self.assertIn("compilation", got.reason)

    def test_more_sources_beat_a_single_source_on_equal_years(self):
        got = en.choose_album(None, [AC("A", "vocadb", "album", 2024), AC("B", "itunes", "album", 2024), AC("B", "musicbrainz", "album", 2024)], "T")
        self.assertEqual(got.name, "B")

    def test_album_beats_single_on_full_tie(self):
        got = en.choose_album(None, [AC("T", "itunes", "single", 2024), AC("Full", "itunes", "album", 2024)], "T")
        self.assertEqual(got.name, "Full")

    def test_only_compilations_keeps_the_current_one(self):
        cur = AC("Best Hits", "ytm", "compilation", 2025, 7, 20)
        got = en.choose_album(cur, [AC("Other Best Of", "itunes", "compilation", 2024)], "T")
        self.assertIs(got.album, cur)
        self.assertIn("compilation", got.reason)

    def test_nothing_found_uses_the_title(self):
        got = en.choose_album(None, [], "MTMTM")
        self.assertEqual((got.name, got.fallback), ("MTMTM", True))
        self.assertEqual(en.choose_album(None, [], "MTMTM", single_album_suffix=True).name, "MTMTM - Single")
        self.assertIsNone(en.choose_album(None, [], "").name)


class SourcesTest(unittest.TestCase):
    def test_vocadb(self):
        song, albums = en.vocadb_lookup(client(full_net()), compilation_meta())
        self.assertEqual(song.extra["song_id"], 77)
        self.assertEqual([(a.name, a.kind, a.year) for a in albums], [("MTMTM", "single", 2024), ("Vocaloid Best Hits 2025", "compilation", 2025)])

    def test_musicbrainz_skips_bootlegs_and_reads_track_numbers(self):
        mbid, albums = en.musicbrainz_lookup(client(full_net()), compilation_meta())
        self.assertEqual(mbid, "rec-1")
        self.assertEqual([(a.name, a.kind, a.track_no, a.track_total) for a in albums],
                         [("MTMTM", "single", 1, 1), ("Vocaloid Best Hits 2025", "compilation", 7, 20)])

    def test_itunes_filters_unrelated_songs_and_enlarges_art(self):
        albums = en.itunes_lookup(client(full_net()), compilation_meta())
        self.assertEqual([(a.name, a.kind, a.year, a.track_no) for a in albums], [("MTMTM - Single", "single", 2024, 1)])
        self.assertTrue(albums[0].cover_url.endswith("/1200x1200bb.jpg"))

    def test_japanese_titles_ask_the_japanese_store_first(self):
        net = full_net()
        en.itunes_lookup(client(net), TrackMeta(title="千本桜", artists=["黒うさP"]))
        self.assertEqual([c[1]["country"] for c in net.calls if c[0] == "itunes.apple.com"], ["jp", "us"])


class EnrichTest(unittest.TestCase):
    def test_compilation_track_gets_its_original_album(self):
        meta = compilation_meta()
        rep = en.enrich(meta, client(full_net()))
        self.assertEqual((meta.album, meta.track_no, meta.track_total, meta.year, meta.album_type), ("MTMTM - Single", 1, 1, 2024, "single"))
        self.assertEqual((meta.vocadb_id, meta.mbid, meta.producers, meta.vocalists), (77, "rec-1", ["TAK"], ["Hatsune Miku"]))
        self.assertEqual(meta.album_artist, "TAK")
        self.assertIsNone(meta.album_id)
        self.assertEqual(set(rep.sources_used), {"vocadb", "musicbrainz", "itunes"})

    def test_good_ytm_album_is_not_touched(self):
        meta = TrackMeta(title="MTMTM", artists=["TAK"], album="MTMTM - Single", album_id="MPREb_1", album_type="Single", year=2024,
                         track_no=1, track_total=1, duration=185.0, album_artist="TAK")
        en.enrich(meta, client(full_net()))
        self.assertEqual((meta.album, meta.album_id, meta.track_no, meta.album_artist), ("MTMTM - Single", "MPREb_1", 1, "TAK"))
        self.assertEqual(meta.vocadb_id, 77)

    def test_music_video_without_album_finds_one(self):
        meta = TrackMeta(title="MTMTM", artists=["TAK"], duration=185.0, source_kind="mv")
        en.enrich(meta, client(full_net()))
        self.assertEqual((meta.album, meta.track_no, meta.year), ("MTMTM - Single", 1, 2024))

    def test_failing_sources_are_skipped(self):
        meta = compilation_meta()
        rep = en.enrich(meta, client(full_net(fail=("vocadb.net", "itunes.apple.com"))))
        self.assertEqual(meta.album, "MTMTM")
        self.assertTrue(any(n.startswith("vocadb") for n in rep.notes))
        self.assertTrue(any(n.startswith("itunes") for n in rep.notes))

    def test_everything_down_keeps_a_compilation_rather_than_nothing(self):
        meta = compilation_meta()
        en.enrich(meta, client(FakeNet(fail=("vocadb.net", "musicbrainz.org", "itunes.apple.com"))))
        self.assertEqual((meta.album, meta.track_no), ("Vocaloid Best Hits 2025", 7))

    def test_nothing_known_falls_back_to_the_title(self):
        meta = TrackMeta(title="Rare Song", artists=["Nobody"], duration=100.0, track_no=3)
        en.enrich(meta, client(FakeNet(vocadb={"items": []}, mb={"recordings": []}, itunes={"results": []})), single_album_suffix=True)
        self.assertEqual((meta.album, meta.track_no), ("Rare Song - Single", None))

    def test_only_chosen_sources_are_called(self):
        net = full_net()
        en.enrich(compilation_meta(), client(net), sources=("itunes",))
        self.assertEqual({c[0] for c in net.calls}, {"itunes.apple.com"})


class CliTest(TempHome):
    def test_enrich_command_with_a_recording_round_trip(self):
        from app.cli.main import main

        with tempfile.TemporaryDirectory() as d:
            meta_file = f"{d}/meta.json"
            Path(meta_file).write_text(json.dumps(compilation_meta().to_dict()), encoding="utf-8")
            rec = RecordingTransport(full_net(), f"{d}/cap")
            en.enrich(compilation_meta(), HttpClient(transport=rec, intervals={}, retries=0))
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                code = main(["enrich", "--meta", meta_file, "--replay", f"{d}/cap", "--json", f"{d}/out.json"])
            self.assertEqual(code, 0)
            text = out.getvalue()
            self.assertIn("album:", text)
            self.assertIn("MTMTM - Single", text)
            self.assertEqual(json.loads(Path(f"{d}/out.json").read_text(encoding="utf-8"))["album"], "MTMTM - Single")

    def test_needs_a_title(self):
        from app.cli.main import main

        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(["enrich"]), 2)


FX = Path(__file__).parent / "fixtures"


class RealCaptureTest(TempHome):

    def meta(self, video_id):
        from app.core.meta import ytm

        meta, _ = ytm.track_details(ytm.ReplayBackend(FX / "ytm_replay"), video_id)
        return meta

    def enrich(self, meta):
        from app.core.http import ReplayTransport

        return en.enrich(meta, HttpClient(transport=ReplayTransport(FX / "enrich_replay"), intervals={}, retries=0))

    def test_real_ytm_answers_parse(self):
        m = self.meta("crdr5HNJemk")
        self.assertEqual((m.title, m.artists, m.album, m.album_artist, m.album_type, m.year, m.track_no, m.track_total, m.source_kind),
                         ("I Wish That I Could Fall", ["Jamie Paige"], "I Wish That I Could Fall", "Jamie Paige", "Single", 2024, 1, 1, "topic"))
        v = self.meta("FftLImzl1-k")
        self.assertEqual((v.source_kind, v.album, v.duration), ("mv", None, 298.0))

    def test_topic_track_keeps_its_single(self):
        m = self.meta("crdr5HNJemk")
        rep = self.enrich(m)
        self.assertEqual((m.album, m.track_no, m.track_total, m.year), ("I Wish That I Could Fall", 1, 1, 2024))
        self.assertEqual((m.vocadb_id, m.mbid, m.producers, m.vocalists), (682445, "63a1e1fa-2438-4e73-9e9f-c395221de032", ["Jamie Paige"], ["Synthesizer V AI Megpoid"]))
        self.assertIn("3 other source(s)", rep.choice.reason)

    def test_music_video_gets_the_single_not_the_later_album(self):
        m = self.meta("FftLImzl1-k")
        rep = self.enrich(m)
        self.assertEqual((m.album, m.track_no, m.track_total, m.year, m.album_type), ("I Wish That I Could Fall - Single", 1, 1, 2024, "single"))
        self.assertIn("2024-10-05", rep.choice.reason)

    def test_demo_and_soundtrack_releases_are_ignored(self):
        rep = self.enrich(self.meta("FftLImzl1-k"))
        names = {c.name for c in rep.candidates if c.source == "musicbrainz"}
        self.assertFalse(any("Jam Pack" in n or "Content Companion" in n for n in names), names)
        self.assertEqual(len([c for c in rep.candidates if c.source == "musicbrainz" and c.name == "Constant Companions" and c.year == 2024]), 1)


class ChooseByDateTest(unittest.TestCase):
    def test_same_year_is_decided_by_the_day(self):
        single = AC("Song", "musicbrainz", "single", 2024, 1, 1, date="2024-10-05")
        album = AC("Full Album", "musicbrainz", "album", 2024, 4, 11, date="2024-10-25")
        self.assertEqual(en.choose_album(None, [album, single], "Song").name, "Song")

    def test_a_known_day_beats_an_unknown_day_only_when_earlier(self):
        a = AC("A", "itunes", "album", 2024)
        b = AC("B", "vocadb", "single", 2024, date="2024-03")
        self.assertEqual(en.choose_album(None, [a, b], "T").name, "B")

    def test_dedupe(self):
        c = AC("X", "musicbrainz", "album", 2024, 4, 11, date="2024-10-25")
        self.assertEqual(len(en.dedupe([c, AC("X", "musicbrainz", "album", 2024, 4, 11, date="2024-10-25"), AC("X", "itunes", "album", 2024, 4, 11)])), 2)
