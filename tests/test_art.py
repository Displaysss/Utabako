import base64
import contextlib
import io
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from app.core.http import HttpClient, HttpError, RawResponse, RecordingTransport, ReplayTransport, TransportError
from app.core.lyrics.providers import vocadb
from app.core.meta import art
from app.core.meta import enrich as en
from app.core.models import TrackMeta
from app.core.settings import Settings, SettingsError
from tests.helpers import TempHome

try:
    from PIL import Image
except ImportError:
    Image = None

needs_pillow = unittest.skipUnless(Image, "Pillow is not installed")
FX = Path(__file__).parent / "fixtures"


def image_bytes(w=800, h=800, color=(30, 120, 200), fmt="JPEG", mode="RGB", bars=0):
    im = Image.new(mode, (w, h), (0, 0, 0) if bars else color)
    if bars:
        im.paste(color, (0, bars, w, h - bars))
    out = io.BytesIO()
    im.save(out, fmt)
    return out.getvalue()


class FakeNet:

    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def send(self, method, url, params, headers, timeout):
        self.calls.append(url)
        item = self.routes.get(url, 404)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, int):
            return RawResponse(item, {}, "")
        return RawResponse(200, {"content-type": "image/jpeg"}, "", item)

    def close(self):
        pass


def http(routes, retries=0):
    net = FakeNet(routes)
    return HttpClient(transport=net, intervals={}, retries=retries, sleep=lambda s: None), net


def cand(name, source, kind="album", year=2024, ref="", cover=None, track=None, total=None, date=None):
    return en.AlbumCandidate(name, source, kind, year, track, total, "", ref, cover, True, date)


ITUNES = "https://is1-ssl.mzstatic.com/image/thumb/x/artwork.jpg/1200x1200bb.jpg"
YT_ART = "https://yt3.googleusercontent.com/abc=w544-h544-l90-rj"
YT_ART_BIG = "https://yt3.googleusercontent.com/abc=w1200-h1200-l90-rj"
FRAME = "https://i.ytimg.com/vi/VID/hq720.jpg?sqp=x&rs=y"
CAA = "https://coverartarchive.org/release/rel-1/front-1200"
VOCA = "https://vocadb.net/Album/CoverPicture/48139"


def topic_meta():
    return TrackMeta(title="Song", artists=["Artist"], album="Song", album_type="Single", year=2024, source_kind="topic", cover_url=YT_ART)


def mv_meta():
    return TrackMeta(title="Song", artists=["Artist"], source_kind="mv", cover_url=FRAME)


def single_candidates():
    return [cand("Song - Single", "itunes", "single", cover=ITUNES, ref="1"), cand("Song", "musicbrainz", "single", ref="rel-1"),
            cand("Song", "vocadb", "single", ref="48139", cover=VOCA),
            cand("Other Album", "itunes", "album", cover="https://is1-ssl.mzstatic.com/image/thumb/o/1200x1200bb.jpg", ref="2")]


def report_for(meta, cands, current=None):
    choice = en.choose_album(current, cands, meta.title)
    return en.EnrichReport(candidates=cands, choice=choice)


class UrlTest(unittest.TestCase):
    def test_google_size_is_raised(self):
        self.assertEqual(art.raise_google_size(YT_ART), YT_ART_BIG)
        self.assertEqual(art.raise_google_size("https://lh3.googleusercontent.com/x=s60-c"), "https://lh3.googleusercontent.com/x=s60-c")
        self.assertEqual(art.raise_google_size(FRAME), FRAME)

    def test_itunes_size(self):
        self.assertEqual(art.itunes_size("https://is1-ssl.mzstatic.com/image/thumb/x/artwork.jpg/100x100bb.jpg"), ITUNES)
        self.assertEqual(art.itunes_size("https://example.com/100x100bb.jpg"), "https://example.com/100x100bb.jpg")

    def test_video_frame_and_google_image_are_told_apart(self):
        self.assertTrue(art.is_video_frame(FRAME))
        self.assertFalse(art.is_video_frame(YT_ART))
        self.assertTrue(art.is_google_image(YT_ART))


class CandidateOrderTest(unittest.TestCase):
    def test_topic_track_with_its_own_album(self):
        m = topic_meta()
        cands = single_candidates()
        current = en.ytm_candidate(m)
        rep = report_for(m, cands, current)
        out = art.cover_candidates(m, rep.candidates + [current], rep.choice)
        self.assertEqual([c.source for c in out], ["ytm", "itunes", "coverartarchive", "vocadb"])
        self.assertEqual(out[0].url, YT_ART_BIG)

    def test_music_video_gets_the_album_art_and_the_frame_last(self):
        m = mv_meta()
        rep = report_for(m, single_candidates())
        out = art.cover_candidates(m, rep.candidates, rep.choice)
        self.assertEqual([c.source for c in out], ["itunes", "coverartarchive", "vocadb", "video"])
        self.assertFalse(out[-1].square)

    def test_art_of_another_album_is_never_used(self):
        m = mv_meta()
        out = art.cover_candidates(m, single_candidates(), report_for(m, single_candidates()).choice)
        self.assertNotIn("https://is1-ssl.mzstatic.com/image/thumb/o/1200x1200bb.jpg", [c.url for c in out])

    def test_compilation_art_of_the_ytm_track_is_dropped_when_the_album_changes(self):
        m = TrackMeta(title="Song", artists=["Artist"], album="Best of Artist", album_type="Album", source_kind="topic", cover_url=YT_ART)
        current = en.ytm_candidate(m)
        self.assertEqual(current.kind, "compilation")
        rep = report_for(m, single_candidates(), current)
        self.assertEqual(rep.choice.name, "Song - Single")
        out = art.cover_candidates(m, rep.candidates, rep.choice)
        self.assertNotIn("ytm", [c.source for c in out])
        self.assertEqual(out[0].source, "itunes")

    def test_without_a_report_only_what_ytm_gave_is_known(self):
        self.assertEqual([c.source for c in art.cover_candidates(topic_meta())], ["ytm"])
        self.assertEqual([c.source for c in art.cover_candidates(mv_meta())], ["video"])

    def test_at_most_three_musicbrainz_releases_are_tried(self):
        m = mv_meta()
        cands = [cand("Song", "musicbrainz", "single", ref=f"rel-{i}") for i in range(6)] + [cand("Song - Single", "itunes", "single")]
        out = art.cover_candidates(m, cands, report_for(m, cands).choice)
        self.assertEqual(len([c for c in out if c.source == "coverartarchive"]), 3)

    def test_nothing_known_gives_no_candidates(self):
        self.assertEqual(art.cover_candidates(TrackMeta(title="x")), [])


class ArtistCandidateTest(unittest.TestCase):
    PICS = [{"id": 5, "name": "Marcy", "aliases": [], "category": "other"},
            {"id": 7, "name": "Megpoid", "aliases": [], "category": "vocalist"},
            {"id": 3, "name": "Someone P", "aliases": [], "category": "producer"},
            {"id": 1, "name": "Artist", "aliases": ["アーティスト"], "category": "producer"}]

    def test_credited_artist_first_then_other_producers_only(self):
        out = art.artist_candidates(TrackMeta(title="x", artists=["Artist"]), self.PICS)
        self.assertEqual([c.label for c in out], ["Artist", "Someone P"])
        self.assertTrue(out[0].url.endswith("/Artist/Picture/1"))

    def test_match_by_alias(self):
        out = art.artist_candidates(TrackMeta(title="x", artists=["アーティスト"]), self.PICS)
        self.assertEqual(out[0].label, "Artist")

    def test_vocalist_only_when_credited(self):
        out = art.artist_candidates(TrackMeta(title="x", artists=["Megpoid"]), self.PICS)
        self.assertEqual(out[0].label, "Megpoid")

    def test_none_known(self):
        self.assertEqual(art.artist_candidates(TrackMeta(title="x"), None), [])


@needs_pillow
class ProcessImageTest(unittest.TestCase):
    def open(self, img):
        return Image.open(io.BytesIO(img.data))

    def test_large_cover_is_scaled_down_to_a_jpeg(self):
        r = art.process_image(image_bytes(2000, 2000, fmt="PNG"), max_px=1000)
        self.assertEqual((r.width, r.height, r.mime, r.original), (1000, 1000, "image/jpeg", (2000, 2000)))
        self.assertEqual(self.open(r).format, "JPEG")
        self.assertIn("scaled", r.note)

    def test_small_image_is_never_enlarged(self):
        r = art.process_image(image_bytes(400, 400))
        self.assertEqual((r.width, r.height), (400, 400))

    def test_transparency_is_flattened_on_white(self):
        im = Image.new("RGBA", (50, 50), (0, 0, 0, 0))
        out = io.BytesIO()
        im.save(out, "PNG")
        r = art.process_image(out.getvalue())
        self.assertEqual(self.open(r).getpixel((10, 10)), (255, 255, 255))

    def test_video_frame_loses_its_bars_and_becomes_a_square(self):
        r = art.process_image(image_bytes(480, 360, (200, 50, 50), bars=45), square=True)
        self.assertEqual((r.width, r.height), (270, 270))
        self.assertIn("black bars removed", r.note)
        self.assertIn("square", r.note)

    def test_wide_frame_is_cropped_in_the_middle(self):
        im = Image.new("RGB", (160, 90), (0, 0, 255))
        im.paste((255, 0, 0), (60, 0, 100, 90))
        out = io.BytesIO()
        im.save(out, "PNG")
        r = art.process_image(out.getvalue(), square=True)
        self.assertEqual((r.width, r.height), (90, 90))
        self.assertGreater(self.open(r).getpixel((45, 45))[0], 200)

    def test_a_dark_cover_is_not_cut_into(self):
        im = Image.new("RGB", (400, 400), (0, 0, 0))
        im.paste((255, 255, 255), (180, 180, 220, 220))
        out = io.BytesIO()
        im.save(out, "PNG")
        r = art.process_image(out.getvalue(), square=True)
        self.assertEqual((r.width, r.height), (400, 400))

    def test_not_square_stays_when_cropping_is_off(self):
        r = art.process_image(image_bytes(600, 300))
        self.assertEqual((r.width, r.height), (600, 300))

    def test_broken_data_raises_art_error(self):
        with self.assertRaises(art.ArtError):
            art.process_image(b"<html>not an image</html>")

    def test_to_picture(self):
        p = art.process_image(image_bytes(300, 300)).to_picture()
        self.assertEqual((p.mime, p.data[:2]), ("image/jpeg", b"\xff\xd8"))


class StoreTest(TempHome):
    def test_put_get_and_unknown(self):
        s = art.ArtStore(Path(self.home) / "a")
        self.assertIsNone(s.get("https://x/1"))
        s.put("https://x/1", b"abc")
        self.assertEqual(s.get("https://x/1"), b"abc")

    def test_prune_removes_the_least_recently_used(self):
        t = [1000.0]
        s = art.ArtStore(Path(self.home) / "a", limit=250, now=lambda: t[0])
        for i, url in enumerate(("a", "b", "c")):
            s.put(url, b"x" * 100)
            os.utime(s._path(url), (1000 + i, 1000 + i))
        t[0] = 5000.0
        s.get("a")
        self.assertEqual(s.prune(), 1)
        self.assertIsNone(s.get("b"))
        self.assertIsNotNone(s.get("a"))

    def test_clear(self):
        s = art.ArtStore(Path(self.home) / "a")
        s.put("u", b"1")
        s.put("v", b"2")
        self.assertEqual(s.clear(), 2)
        self.assertEqual(s.size(), 0)


@needs_pillow
class FetchChainTest(TempHome):
    def fetch(self, routes, meta=None, cands=None, store=True, **kw):
        meta = meta or mv_meta()
        client, net = http(routes)
        rep = report_for(meta, cands or single_candidates())
        st = art.ArtStore(Path(self.home) / "art") if store else None
        return art.fetch_art(meta, client, rep, st, **kw), net, meta

    def test_first_source_wins(self):
        res, net, meta = self.fetch({ITUNES: image_bytes(1200, 1200)})
        self.assertEqual((res.cover.source, res.cover.width), ("itunes", 1000))
        self.assertEqual(net.calls, [ITUNES])
        self.assertEqual(meta.cover_url, ITUNES)

    def test_a_missing_picture_falls_through_to_the_next_source(self):
        res, net, _ = self.fetch({ITUNES: 404, CAA: image_bytes(900, 900)})
        self.assertEqual(res.cover.source, "coverartarchive")
        self.assertTrue(any("iTunes" in n and "404" in n for n in res.notes))

    def test_errors_and_broken_images_are_skipped(self):
        res, _, _ = self.fetch({ITUNES: 500, CAA: b"not an image", VOCA: image_bytes(700, 700)})
        self.assertEqual(res.cover.source, "vocadb")
        self.assertTrue(any("HTTP 500" in n for n in res.notes))
        self.assertTrue(any("not a readable image" in n for n in res.notes))

    def test_connection_failure_is_skipped_too(self):
        res, _, _ = self.fetch({ITUNES: TransportError("boom"), CAA: image_bytes(600, 600)})
        self.assertEqual(res.cover.source, "coverartarchive")

    def test_a_small_picture_is_a_spare_and_a_better_one_wins(self):
        res, _, _ = self.fetch({ITUNES: image_bytes(200, 200), CAA: image_bytes(640, 640)})
        self.assertEqual((res.cover.source, res.cover.width), ("coverartarchive", 640))
        self.assertTrue(any("spare" in n for n in res.notes))

    def test_a_small_picture_is_used_when_nothing_better_exists(self):
        res, _, _ = self.fetch({ITUNES: image_bytes(200, 200)})
        self.assertEqual((res.cover.source, res.cover.width), ("itunes", 200))
        self.assertTrue(res.cover.low_resolution)
        self.assertTrue(any("nothing better" in n for n in res.notes))

    def test_video_frame_is_the_last_resort_and_is_cropped(self):
        res, _, _ = self.fetch({FRAME: image_bytes(1280, 720, (10, 200, 10))})
        self.assertEqual((res.cover.source, res.cover.width, res.cover.height), ("video", 720, 720))

    def test_square_crop_setting_off_keeps_the_frame_wide(self):
        res, _, _ = self.fetch({FRAME: image_bytes(1280, 720)}, square_crop=False)
        self.assertEqual((res.cover.width, res.cover.height), (1000, 563))

    def test_album_art_is_not_cropped_even_when_not_square(self):
        res, _, _ = self.fetch({ITUNES: image_bytes(1200, 1000)})
        self.assertEqual((res.cover.width, res.cover.height), (1000, 833))

    def test_size_setting_is_used(self):
        res, _, _ = self.fetch({ITUNES: image_bytes(1200, 1200)}, cover_px=600)
        self.assertEqual(res.cover.width, 600)

    def test_nothing_found(self):
        res, _, meta = self.fetch({})
        self.assertIsNone(res.cover)
        self.assertIn("no cover found", res.notes)
        self.assertEqual(meta.cover_url, FRAME)

    def test_second_run_uses_the_disk_cache(self):
        routes = {ITUNES: image_bytes(1200, 1200)}
        self.fetch(routes)
        res, net, _ = self.fetch(routes)
        self.assertEqual(net.calls, [])
        self.assertEqual(res.cover.source, "itunes")

    def test_a_failed_download_is_not_cached(self):
        self.fetch({ITUNES: 404})
        res, net, _ = self.fetch({ITUNES: image_bytes(900, 900)})
        self.assertEqual(res.cover.source, "itunes")

    def test_works_without_a_store(self):
        res, _, _ = self.fetch({ITUNES: image_bytes(900, 900)}, store=False)
        self.assertEqual(res.cover.source, "itunes")

    def test_artist_picture_only_on_request(self):
        meta = topic_meta()
        rep = report_for(meta, single_candidates(), en.ytm_candidate(meta))
        rep.artist_pictures = [{"id": 1, "name": "Artist", "aliases": [], "category": "producer"}]
        routes = {YT_ART_BIG: image_bytes(1200, 1200), "https://vocadb.net/Artist/Picture/1": image_bytes(800, 1000)}
        client, net = http(routes)
        res = art.fetch_art(meta, client, rep)
        self.assertIsNone(res.artist)
        self.assertNotIn("https://vocadb.net/Artist/Picture/1", net.calls)
        res = art.fetch_art(meta, client, rep, want_artist=True, artist_px=500)
        self.assertEqual((res.artist.width, res.artist.height), (400, 500))
        self.assertEqual(meta.artist_image_url, "https://vocadb.net/Artist/Picture/1")

    def test_artist_without_a_picture_is_reported(self):
        meta = topic_meta()
        client, _ = http({YT_ART_BIG: image_bytes(1200, 1200)})
        res = art.fetch_art(meta, client, report_for(meta, single_candidates(), en.ytm_candidate(meta)), want_artist=True)
        self.assertIsNone(res.artist)
        self.assertTrue(any("artist picture" in n for n in res.notes))


class BinaryHttpTest(unittest.TestCase):
    def test_bytes_come_back_intact(self):
        c, _ = http({"https://x/i": b"\xff\xd8\x00\x01binary"})
        self.assertEqual(c.get_bytes("https://x/i"), b"\xff\xd8\x00\x01binary")

    def test_503_is_retried(self):
        net = FakeNet({})
        script = [RawResponse(503, {}, ""), RawResponse(200, {}, "", b"ok")]
        net.send = lambda *a, **k: script.pop(0)
        c = HttpClient(transport=net, intervals={}, retries=2, sleep=lambda s: None)
        self.assertEqual(c.get_bytes("https://x/i"), b"ok")

    def test_404_gives_none_when_asked(self):
        c, _ = http({})
        self.assertIsNone(c.get_bytes("https://x/i", none_on_404=True))
        with self.assertRaises(HttpError):
            c.get_bytes("https://x/i")

    def test_too_large_is_refused(self):
        c, _ = http({"https://x/i": b"x" * 50})
        with self.assertRaises(HttpError):
            c.get_bytes("https://x/i", max_bytes=10)

    def test_recording_keeps_binary_bodies_and_replay_serves_them(self):
        with tempfile.TemporaryDirectory() as d:
            net = FakeNet({"https://x/i": b"\x00\x01\x02\xff"})
            with HttpClient(transport=RecordingTransport(net, d), intervals={}, retries=0) as c:
                c.get_bytes("https://x/i")
            saved = json.loads(next(Path(d).glob("*.json")).read_text(encoding="utf-8"))
            self.assertEqual(base64.b64decode(saved["content_b64"]), b"\x00\x01\x02\xff")
            with HttpClient(transport=ReplayTransport(d), intervals={}, retries=0) as c:
                self.assertEqual(c.get_bytes("https://x/i"), b"\x00\x01\x02\xff")

    def test_text_responses_are_unchanged(self):
        net = FakeNet({})
        net.send = lambda *a, **k: RawResponse(200, {}, '{"a": 1}')
        c = HttpClient(transport=net, intervals={}, retries=0)
        self.assertEqual(c.get_json("https://x/j"), {"a": 1})


class VocaDbPictureTest(unittest.TestCase):
    ITEM = {"albums": [{"name": "A", "id": 9, "discType": "Single", "coverPictureMime": "image/jpeg"}, {"name": "B", "id": 10, "discType": "Album"}],
            "artists": [{"categories": "Vocalist", "name": "Miku", "artist": {"id": 2, "name": "Miku", "pictureMime": "image/png"}},
                        {"categories": "Producer", "name": "P", "artist": {"id": 1, "name": "P", "additionalNames": "Pee, ピー", "pictureMime": "image/jpeg"}},
                        {"categories": "Producer", "name": "NoPic", "artist": {"id": 3, "name": "NoPic"}},
                        {"categories": "Other", "name": "Mix", "artist": {"id": 4, "name": "Mix", "pictureMime": "image/jpeg"}}]}

    def test_albums_carry_id_and_cover_flag(self):
        a, b = vocadb.album_entries(self.ITEM)
        self.assertEqual((a["id"], a["has_cover"], b["id"], b["has_cover"]), (9, True, 10, False))

    def test_artists_with_pictures_producers_first(self):
        got = vocadb.artist_pictures(self.ITEM)
        self.assertEqual([(g["id"], g["category"]) for g in got], [(1, "producer"), (4, "other"), (2, "vocalist")])
        self.assertEqual(got[0]["aliases"], ["Pee", "ピー"])

    def test_only_albums_with_a_cover_get_a_cover_url(self):
        from tests.test_enrich import full_net

        item = {"id": 1, "defaultName": "S", "artistString": "P", "lengthSeconds": 200, **self.ITEM}
        net = FakeNet({})
        net.send = lambda m, url, p, h, t: RawResponse(200, {}, json.dumps({"items": [item]}))
        found = en.vocadb_lookup(HttpClient(transport=net, intervals={}, retries=0), TrackMeta(title="S", artists=["P"], duration=200))[1]
        self.assertEqual({c.name: c.cover_url for c in found}, {"A": "https://vocadb.net/Album/CoverPicture/9", "B": None})


class SettingsTest(TempHome):
    def test_defaults(self):
        s = Settings()
        self.assertEqual((s.cover_max_px, s.artist_picture_max_px, s.cover_jpeg_quality, s.cover_square_crop), (1000, 500, 90, True))

    def test_ranges(self):
        self.assertEqual(Settings.coerce("cover_max_px", "1400"), 1400)
        for key, bad in (("cover_max_px", "50"), ("cover_jpeg_quality", "101"), ("artist_picture_max_px", "5000")):
            with self.assertRaises(SettingsError):
                Settings.coerce(key, bad)
        self.assertIs(Settings.coerce("cover_square_crop", "off"), False)


class RealCaptureArtTest(TempHome):

    def meta(self, video_id):
        from app.core.meta import ytm

        return ytm.track_details(ytm.ReplayBackend(FX / "ytm_replay"), video_id)[0]

    def enrich(self, meta):
        client = HttpClient(transport=ReplayTransport(FX / "enrich_replay"), intervals={}, retries=0)
        return en.enrich(meta, client)

    def test_music_video_candidates_in_order(self):
        m = self.meta("FftLImzl1-k")
        rep = self.enrich(m)
        out = art.cover_candidates(m, rep.candidates, rep.choice)
        self.assertEqual([c.source for c in out], ["itunes", "coverartarchive", "vocadb", "video"])
        self.assertIn("mzstatic.com", out[0].url)
        self.assertTrue(out[0].url.endswith("/1200x1200bb.jpg"))
        self.assertTrue(out[2].url.endswith("/Album/CoverPicture/48139"))
        self.assertTrue(art.is_video_frame(out[3].url))

    def test_topic_track_starts_with_its_own_art_raised_to_1200(self):
        m = self.meta("crdr5HNJemk")
        rep = self.enrich(m)
        out = art.cover_candidates(m, rep.candidates, rep.choice)
        self.assertEqual(out[0].source, "ytm")
        self.assertTrue(out[0].url.endswith("=w1200-h1200-l90-rj"))
        self.assertNotIn("Constant Companions", [c.label for c in out])

    def test_artist_picture_is_the_credited_producer(self):
        m = self.meta("crdr5HNJemk")
        rep = self.enrich(m)
        out = art.artist_candidates(m, rep.artist_pictures)
        self.assertEqual([(c.label, c.url[-6:]) for c in out], [("Jamie Paige", "/23155")])


def run_cli(*argv):
    from app.cli.main import main

    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(list(argv))
    return code, out.getvalue(), err.getvalue()


@needs_pillow
class CliTest(TempHome):
    def capture(self, d, extra=None):
        shutil.copytree(FX / "enrich_replay", f"{d}/cap")
        itunes_url = None
        for f in Path(f"{d}/cap").glob("*.json"):
            rec = json.loads(f.read_text(encoding="utf-8"))
            if "itunes.apple.com" in rec["url"]:
                for item in json.loads(rec["text"])["results"]:
                    if item.get("collectionName") == "I Wish That I Could Fall - Single":
                        itunes_url = item["artworkUrl100"].replace("100x100bb", "1200x1200bb")
        self.assertTrue(itunes_url)
        routes = {itunes_url: image_bytes(1200, 1200, (10, 90, 200)), **(extra or {})}
        for i, (url, data) in enumerate(routes.items(), 900):
            Path(f"{d}/cap/{i}.json").write_text(json.dumps({"method": "GET", "url": url, "params": {}, "status": 200, "text": "",
                                                              "content_b64": base64.b64encode(data).decode()}), encoding="utf-8")

    def meta_file(self, d, video_id):
        from app.core.meta import ytm

        meta = ytm.track_details(ytm.ReplayBackend(FX / "ytm_replay"), video_id)[0]
        path = f"{d}/meta.json"
        Path(path).write_text(json.dumps(meta.to_dict()), encoding="utf-8")
        return path

    def test_list_downloads_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            code, out, _ = run_cli("art", "--meta", self.meta_file(d, "FftLImzl1-k"), "--replay", str(FX / "enrich_replay"), "--list", "--out", f"{d}/o")
            self.assertEqual(code, 0)
            self.assertIn("cover candidates:", out)
            self.assertIn("[iTunes]", out)
            self.assertFalse(Path(f"{d}/o").exists())

    def test_music_video_cover_is_written(self):
        with tempfile.TemporaryDirectory() as d:
            self.capture(d)
            code, out, err = run_cli("art", "--meta", self.meta_file(d, "FftLImzl1-k"), "--replay", f"{d}/cap", "--out", f"{d}/o",
                                     "--json", f"{d}/after.json")
            self.assertEqual(code, 0, err)
            self.assertIn("from iTunes", out)
            with Image.open(f"{d}/o/cover.jpg") as img:
                self.assertEqual(img.size, (1000, 1000))
            self.assertIn("mzstatic.com", json.loads(Path(f"{d}/after.json").read_text(encoding="utf-8"))["cover_url"])
            self.assertFalse(Path(f"{d}/o/artist.jpg").exists())

    def test_artist_picture_on_request(self):
        with tempfile.TemporaryDirectory() as d:
            self.capture(d, {"https://vocadb.net/Artist/Picture/23155": image_bytes(600, 800)})
            code, out, _ = run_cli("art", "--meta", self.meta_file(d, "crdr5HNJemk"), "--replay", f"{d}/cap", "--out", f"{d}/o", "--artist")
            self.assertEqual(code, 0)
            with Image.open(f"{d}/o/artist.jpg") as img:
                self.assertEqual(img.size, (375, 500))

    def test_no_cover_found_exits_with_1(self):
        with tempfile.TemporaryDirectory() as d:
            code, out, err = run_cli("art", "--meta", self.meta_file(d, "FftLImzl1-k"), "--replay", str(FX / "enrich_replay"), "--out", f"{d}/o")
            self.assertEqual(code, 1)
            self.assertIn("cover:   none found", out)
            self.assertIn("no cover found", err)

    def test_bad_meta_file(self):
        code, _, err = run_cli("art", "--meta", "/nonexistent/meta.json")
        self.assertEqual(code, 1)
        self.assertIn("cannot read", err)

    def test_cache_stats_and_clear_know_the_picture_folder(self):
        art.ArtStore(Path(self.home) / "art").put("u", b"123")
        self.assertIn("pictures", run_cli("cache", "stats")[1])
        self.assertIn("1 picture file(s) deleted", run_cli("cache", "clear")[1])


if __name__ == "__main__":
    unittest.main()
