import contextlib
import importlib.util
import io
import json
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from app.cli.main import main
from app.core import pipeline as pl
from app.core import settings as settings_mod
from app.core.cache import Cache
from app.core.download import queue as qm
from app.core.download import ytdlp as yd
from app.core.events import EventBus, JobStateChanged, LyricsFound
from app.core.http import HttpClient, RawResponse
from app.core.lyrics.base import Candidate, ProviderError
from app.core.lyrics.resolver import Resolution
from app.core.models import LyricLine, LyricsDoc
from app.core.meta import search as sr
from app.core.meta.ytm import YtmError
from tests.helpers import TempHome
from tests.test_resolve import ALBUM, ATV, OMV, TOPIC_ID, TOPIC_TRACK, VideoBackend, track
from tests.test_search import row

HAS_TOOLS = bool(shutil.which("ffmpeg")) and importlib.util.find_spec("mutagen") is not None
needs_tools = unittest.skipUnless(HAS_TOOLS, "needs ffmpeg and mutagen")
MV_ID = "MVIDEO00001"
TEXT = "Kurousa-P - Senbonzakura"
S = qm.JobState

_MP3 = {}


def real_mp3() -> bytes:
    if "data" not in _MP3:
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "s.mp3"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=22050:cl=mono", "-t", "1", str(out)], check=True)
            _MP3["data"] = out.read_bytes()
    return _MP3["data"]


def ydl_script(calls_audio=None):
    def script(options, url):
        vid = url.split("v=")[-1]
        for hook in options["progress_hooks"]:
            hook({"status": "downloading", "downloaded_bytes": 500, "total_bytes": 1000, "speed": 1.0, "eta": 1,
                  "info_dict": {"acodec": "opus", "abr": 130.0}})
        out = yd_work(options) / f"{vid}.mp3"
        out.write_bytes(calls_audio if calls_audio is not None else real_mp3())
        return {"id": vid, "title": "x", "uploader": "y", "duration": 244, "requested_downloads": [{"filepath": str(out), "acodec": "mp3"}]}
    return script


def yd_work(options) -> Path:
    return Path(options["outtmpl"]["default"]).parent


class FakeYdl:
    def __init__(self, options, script, calls):
        self.options, self.script, self.calls = options, script, calls

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download=True):
        self.calls.append(url)
        return self.script(self.options, url)


def ydl_factory(script):
    calls = []

    def factory(options):
        return FakeYdl(options, script, calls)

    factory.calls = calls
    return factory


class FakeNet:
    def __init__(self, routes=None):
        self.routes, self.calls = routes or {}, []

    def send(self, method, url, params, headers, timeout):
        self.calls.append(url)
        item = self.routes.get(url, 404)
        if isinstance(item, int):
            return RawResponse(item, {}, "")
        return RawResponse(200, {"content-type": "image/jpeg"}, "", item)

    def close(self):
        pass


def jpeg(size=900) -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (size, size), (30, 120, 200)).save(out, "JPEG")
    return out.getvalue()


def synced_doc():
    return LyricsDoc([LyricLine(0.0, "千本桜", "senbonzakura"), LyricLine(5.0, "夜ニ紛レ", "yoru ni magire")], synced=True, source="lrclib")


class FakeResolver:
    def __init__(self, doc=None, on_call=None):
        self.doc, self.calls, self.on_call, self.providers = doc, [], on_call, []

    def resolve(self, query, use_cache=True):
        self.calls.append(query)
        if self.on_call:
            self.on_call()
        return Resolution(self.doc, query, ["fake resolver"], {"timing": "lrclib"} if self.doc else {})


def topic_backend(extra_tracks=(), searches=None):
    topic = dict(TOPIC_TRACK)
    topic["thumbnail"] = [{"url": "https://yt3.googleusercontent.com/abc=w544-h544", "width": 544, "height": 544}]
    s = {(TEXT, "songs"): [row(TOPIC_ID, "Senbonzakura", ["Kurousa-P", "Hatsune Miku"], 244, "Senbonzakura - Single")]}
    s.update(searches or {})
    return VideoBackend([topic, *extra_tracks], s, {"MPREb_" + TOPIC_ID: ALBUM})


def no_sync_engine(request, **kw):
    from app.core.sync.client import SyncError

    raise SyncError("unavailable", "stable-ts is not installed")


COVER_URL = "https://yt3.googleusercontent.com/abc=w1200-h1200-l90-rj"


class Env(TempHome):

    def setUp(self):
        super().setUp()
        self.out = Path(self.home) / "music"
        self.db = Cache(":memory:")
        self.bus = EventBus()
        self.events = []
        self.bus.subscribe(self.events.append)
        self._which = mock.patch.object(yd.shutil, "which", lambda name: "/usr/bin/ffmpeg")
        self._which.start()
        self.queue = None

    def tearDown(self):
        if self.queue:
            self.queue.stop(timeout=3)
        self._which.stop()
        self.db.close()
        super().tearDown()

    def run_jobs(self, *inputs, backend=None, resolver=None, routes=None, script=None, settings=None, sync_runner=None, **options):
        settings = settings or settings_mod.Settings()
        self.net = FakeNet({COVER_URL: jpeg(), **(routes or {})})
        self.factory = ydl_factory(script or ydl_script())
        self.resolver = resolver if resolver is not None else FakeResolver(synced_doc())
        self.backend = backend or topic_backend()
        svc = pl.build_services(settings, backend=self.backend, http=HttpClient(transport=self.net, intervals={}, retries=0),
                                resolver=self.resolver, enricher=None, art_store=None, ydl_factory=self.factory, min_interval=0,
                                sync_runner=sync_runner or no_sync_engine)
        runner = pl.make_pipeline_runner(settings, services=svc)
        self.queue = q = qm.JobQueue(self.db, runner, bus=self.bus, max_concurrent=options.pop("jobs", 1), max_attempts=1, retry_base=0.01, poll=0.02)
        options.setdefault("out", str(self.out))
        jobs = [q.add(text, options)[0] for text in inputs]
        q.start()
        self.assertTrue(q.wait_idle(20))
        q.stop(timeout=3)
        return [q.get(j.id) for j in jobs]


class CheckInputTest(unittest.TestCase):
    def test_accepts_text_video_link_and_id(self):
        for text in (TEXT, "千本桜", "https://music.youtube.com/watch?v=dQw4w9WgXcQ&list=RDAMVM", "dQw4w9WgXcQ"):
            pl.check_input(text)

    def test_refuses_with_a_reason(self):
        for text, word in (("https://www.youtube.com/playlist?list=PLabcdefghijkl", "playlist"),
                           ("https://music.youtube.com/browse/MPREb_abcdef", "album"),
                           ("https://www.youtube.com/@someone", "channel"),
                           ("https://example.com/x", "not a YouTube link"),
                           ("https://www.youtube.com/playlist?list=LL", "login"),
                           ("   ", "empty")):
            with self.assertRaisesRegex(ValueError, word):
                pl.check_input(text)


class FinalizeMetaTest(unittest.TestCase):
    def meta(self, **kw):
        from app.core.models import TrackMeta

        return TrackMeta(**{"title": "x", **kw})

    def test_topic_is_untouched(self):
        m = self.meta(title="Senbonzakura", artists=["Kurousa-P"], source_kind="topic")
        self.assertEqual(pl.finalize_meta(m, []).title, "Senbonzakura")

    def test_music_video_is_cleaned_and_channel_is_the_artist(self):
        notes = []
        m = pl.finalize_meta(self.meta(title="【初音ミク】千本桜 / 黒うさP", artists=["黒うさP"], source_kind="mv"), notes)
        self.assertEqual((m.title, m.artists), ("千本桜", ["黒うさP"]))
        self.assertIn("初音ミク", m.vocalists)
        self.assertTrue(any("title cleaned" in n for n in notes))

    def test_upload_without_a_credit_uses_the_channel_and_says_so(self):
        notes = []
        m = pl.finalize_meta(self.meta(title="Some Song [Official Audio]", artists=["SomeChannel"], source_kind="other"), notes)
        self.assertEqual((m.title, m.artists), ("Some Song", ["SomeChannel"]))
        self.assertTrue(any("channel name" in n for n in notes))


class IdentifyTest(unittest.TestCase):
    def svc(self, backend, enricher=None, **kw):
        return pl.build_services(settings_mod.Settings(), backend=backend, http=HttpClient(transport=FakeNet(), intervals={}, retries=0),
                                 resolver=None, enricher=enricher, art_store=None, **kw)

    def test_text_finds_the_topic_track(self):
        ident = pl.identify(self.svc(topic_backend()), TEXT)
        self.assertEqual((ident.meta.video_id, ident.badge, ident.how), (TOPIC_ID, "Topic", "searched"))
        self.assertEqual((ident.meta.album, ident.meta.track_no), ("Senbonzakura - Single", 1))

    def test_nothing_found(self):
        b = VideoBackend([], {})
        with self.assertRaises(pl.PipelineError) as cm:
            pl.identify(self.svc(b), "zzz qqq unknown")
        self.assertEqual(cm.exception.kind, "not_found")
        self.assertFalse(cm.exception.retryable)

    def test_weak_match_is_refused_with_candidates_unless_accepted(self):
        weak = row("WEAK0000001", "Senbonzakura", ["Someone Else"], 244)
        b = VideoBackend([TOPIC_TRACK], {(TEXT, "songs"): [weak]})
        with self.assertRaises(pl.PipelineError) as cm:
            pl.identify(self.svc(b), TEXT)
        self.assertEqual(cm.exception.kind, "uncertain")
        self.assertEqual(cm.exception.extra["candidates"][0]["video_id"], "WEAK0000001")

    def test_accept_weak_and_pick_by_number(self):
        weak = row(TOPIC_ID, "Senbonzakura", ["Someone Else"], 244)
        b = VideoBackend([TOPIC_TRACK], {(TEXT, "songs"): [weak]}, {"MPREb_" + TOPIC_ID: ALBUM})
        self.assertEqual(pl.identify(self.svc(b), TEXT, {"accept_weak": True}).meta.video_id, TOPIC_ID)
        self.assertEqual(pl.identify(self.svc(b), TEXT, {"pick": "1"}).meta.video_id, TOPIC_ID)
        with self.assertRaisesRegex(ValueError, "no result number 9"):
            pl.identify(self.svc(b), TEXT, {"pick": "9"})

    def test_pick_a_video_id_skips_the_search(self):
        b = topic_backend()
        ident = pl.identify(self.svc(b), TEXT, {"pick": TOPIC_ID})
        self.assertEqual((ident.meta.video_id, ident.how), (TOPIC_ID, "picked"))
        self.assertEqual(b.searched, [])

    def test_music_video_link_becomes_its_topic_track(self):
        mv = track(MV_ID, "Senbonzakura", "Kurousa-P", 246, OMV)
        b = VideoBackend([mv, TOPIC_TRACK], {("Kurousa-P Senbonzakura", "songs"): [row(TOPIC_ID, "Senbonzakura", ["Kurousa-P"], 244, "Senbonzakura - Single")]},
                         {"MPREb_" + TOPIC_ID: ALBUM})
        ident = pl.identify(self.svc(b), f"https://www.youtube.com/watch?v={MV_ID}")
        self.assertTrue(ident.switched)
        self.assertEqual((ident.meta.video_id, ident.how), (TOPIC_ID, "link"))

    def test_prefer_topic_off_keeps_the_video_and_cleans_it(self):
        mv = track(MV_ID, "【初音ミク】Senbonzakura / Kurousa-P", "Kurousa-P", 246, OMV)
        b = VideoBackend([mv], {})
        s = settings_mod.Settings(prefer_topic=False)
        svc = pl.build_services(s, backend=b, http=HttpClient(transport=FakeNet(), intervals={}, retries=0), resolver=None, enricher=None, art_store=None)
        ident = pl.identify(svc, MV_ID)
        self.assertEqual((ident.meta.video_id, ident.badge, ident.meta.title), (MV_ID, "MV", "Senbonzakura"))

    def test_unknown_video_is_not_found_but_a_dead_connection_is_a_network_error(self):
        with self.assertRaises(pl.PipelineError) as cm:
            pl.identify(self.svc(VideoBackend([], {})), "https://youtu.be/dQw4w9WgXcQ")
        self.assertEqual(cm.exception.kind, "not_found")

        class Down(VideoBackend):
            def search(self, *a, **k):
                raise YtmError("search failed: Connection error")

            def get_watch_playlist(self, *a, **k):
                raise YtmError("get_watch_playlist failed: Max retries exceeded (Name or service not known)")

            def get_song(self, *a, **k):
                raise YtmError("get_song failed: Max retries exceeded (Name or service not known)")

        for text in (TEXT, "https://youtu.be/dQw4w9WgXcQ"):
            with self.assertRaises(pl.PipelineError) as cm:
                pl.identify(self.svc(Down([], {})), text)
            self.assertEqual(cm.exception.kind, "network")
            self.assertTrue(cm.exception.retryable)

    def test_playlist_is_refused(self):
        with self.assertRaisesRegex(ValueError, "playlist"):
            pl.identify(self.svc(topic_backend()), "https://www.youtube.com/playlist?list=PLabcdefghijkl")


class WidenTest(unittest.TestCase):

    class Enricher:
        def __init__(self, fail=False):
            self.fail = fail

        def find_songs(self, query):
            if self.fail:
                raise ProviderError("vocadb: down")
            return [Candidate("vocadb", "1", "千本桜", "WhiteFlame", extra={
                "names": ["千本桜", "Senbonzakura"], "producers": ["WhiteFlame"], "producer_aliases": ["Kurousa-P", "黒うさP"],
                "vocalists": ["Hatsune Miku"], "song_id": 1})]

    def backend(self):
        kanji = row("KANJI000001", "千本桜", ["WhiteFlame", "Hatsune Miku"], 244, "Hatsune Miku Best")
        topic = dict(track("KANJI000001", "千本桜", "WhiteFlame", 244, ATV, "Hatsune Miku Best"))
        album = {"title": "Hatsune Miku Best", "type": "Album", "year": "2012", "trackCount": 1, "artists": [{"name": "WhiteFlame"}],
                 "tracks": [{"videoId": "KANJI000001", "title": "千本桜", "trackNumber": 1}]}
        return VideoBackend([topic], {("千本桜 WhiteFlame", "songs"): [kanji]}, {"MPREb_KANJI000001": album})

    def test_widened_query_has_the_new_names(self):
        svc = pl.build_services(settings_mod.Settings(), backend=VideoBackend([], {}), http=HttpClient(transport=FakeNet(), intervals={}, retries=0),
                                resolver=None, enricher=self.Enricher(), art_store=None)
        wide = pl.widen_query(svc, sr.build_query("Senbonzakura Kurousa-P"))
        self.assertIn("千本桜", wide.titles)
        self.assertIn("WhiteFlame", wide.artists)
        self.assertEqual(wide.texts()[0], "千本桜 WhiteFlame")

    def test_second_pass_finds_the_topic_track(self):
        svc = pl.build_services(settings_mod.Settings(), backend=self.backend(), http=HttpClient(transport=FakeNet(), intervals={}, retries=0),
                                resolver=None, enricher=self.Enricher(), art_store=None)
        ident = pl.identify(svc, "Senbonzakura Kurousa-P", {"accept_weak": True})
        self.assertEqual((ident.meta.video_id, ident.badge), ("KANJI000001", "Topic"))
        self.assertTrue(any("widened" in n for n in ident.notes))

    def test_a_failing_vocadb_lookup_changes_nothing(self):
        svc = pl.build_services(settings_mod.Settings(), backend=VideoBackend([], {}), http=HttpClient(transport=FakeNet(), intervals={}, retries=0),
                                resolver=None, enricher=self.Enricher(fail=True), art_store=None)
        self.assertIsNone(pl.widen_query(svc, sr.build_query("Senbonzakura Kurousa-P")))


@needs_tools
class RunTest(Env):
    def test_text_to_finished_file(self):
        (job,) = self.run_jobs(TEXT)
        self.assertEqual(job.state, S.DONE, job.error)
        r = job.result
        final = self.out / "Kurousa-P - Senbonzakura.mp3"
        self.assertEqual(Path(r["path"]), final)
        self.assertTrue(final.exists())
        from app.core.tagger.files import handler_for

        tags = handler_for(str(final)).read(str(final))
        self.assertEqual((tags.title, tags.artist, tags.album, tags.track_no, tags.track_total, tags.year),
                         ("Senbonzakura", "Kurousa-P", "Senbonzakura - Single", 1, 1, 2011))
        self.assertEqual(tags.album_artist, "Kurousa-P")
        self.assertEqual(tags.cover.mime, "image/jpeg")
        self.assertEqual(tags.lyrics_state, "synced")
        self.assertIn("千本桜", tags.lyrics)
        self.assertTrue((self.out / "lyrics" / "Kurousa-P - Senbonzakura.txt").exists())
        self.assertEqual((r["badge"], r["cover"]["width"], r["lyrics"]["state"], r["tags_ok"]), ("Topic", 900, "synced", True))
        self.assertEqual(r["warnings"], [])
        self.assertEqual(self.factory.calls, [f"https://www.youtube.com/watch?v={TOPIC_ID}"])

    def test_states_and_events_follow_the_stages(self):
        (job,) = self.run_jobs(TEXT)
        seen = [e.new for e in self.events if isinstance(e, JobStateChanged)]
        self.assertEqual(seen, ["queued", "downloading", "tagging", "lyrics", "embedding", "done"])
        self.assertTrue([e for e in self.events if isinstance(e, LyricsFound)])
        self.assertEqual(job.meta.title, "Senbonzakura")

    def test_nothing_is_left_behind_in_the_music_folder(self):
        self.run_jobs(TEXT)
        names = sorted(p.name for p in self.out.iterdir())
        self.assertEqual(names, ["Kurousa-P - Senbonzakura.mp3", "lyrics"])

    def test_music_video_link_downloads_the_topic_track(self):
        mv = track(MV_ID, "Senbonzakura", "Kurousa-P", 246, OMV)
        b = VideoBackend([mv, TOPIC_TRACK], {("Kurousa-P Senbonzakura", "songs"): [row(TOPIC_ID, "Senbonzakura", ["Kurousa-P"], 244, "Senbonzakura - Single")]},
                         {"MPREb_" + TOPIC_ID: ALBUM})
        (job,) = self.run_jobs(f"https://youtu.be/{MV_ID}", backend=b)
        self.assertEqual(job.state, S.DONE, job.error)
        self.assertEqual(self.factory.calls, [f"https://www.youtube.com/watch?v={TOPIC_ID}"])

    def test_existing_file_is_skipped_without_any_download(self):
        self.run_jobs(TEXT)
        first = self.factory.calls[:]
        (job,) = self.run_jobs(TEXT)
        self.assertTrue(job.result["skipped"])
        self.assertEqual(self.factory.calls, [])
        self.assertEqual(first, [f"https://www.youtube.com/watch?v={TOPIC_ID}"])

    def test_exists_rename_and_overwrite(self):
        self.run_jobs(TEXT)
        (job,) = self.run_jobs(TEXT, exists="rename")
        self.assertEqual(Path(job.result["path"]).name, "Kurousa-P - Senbonzakura (2).mp3")
        self.assertTrue(job.result["renamed"])
        (job,) = self.run_jobs(TEXT, exists="overwrite")
        self.assertEqual(Path(job.result["path"]).name, "Kurousa-P - Senbonzakura.mp3")
        self.assertEqual(len(list(self.out.glob("*.mp3"))), 2)

    def test_no_lyrics_found_is_a_warning_not_a_failure(self):
        (job,) = self.run_jobs(TEXT, resolver=FakeResolver(None))
        self.assertEqual(job.state, S.DONE)
        self.assertIn("no lyrics found", job.result["warnings"])
        self.assertFalse((self.out / "lyrics").exists())

    def test_no_lyrics_option_does_not_ask_the_resolver(self):
        (job,) = self.run_jobs(TEXT, no_lyrics=True)
        self.assertEqual((job.state, self.resolver.calls), (S.DONE, []))

    def test_plain_lyrics_warn_about_missing_timestamps(self):
        doc = LyricsDoc([LyricLine(None, "a"), LyricLine(None, "b")], synced=False, source="wiki")
        (job,) = self.run_jobs(TEXT, resolver=FakeResolver(doc))
        self.assertTrue(any("no timestamps" in w for w in job.result["warnings"]))
        self.assertEqual(job.result["lyrics"]["state"], "plain")

    def test_missing_cover_is_a_warning(self):
        (job,) = self.run_jobs(TEXT, routes={COVER_URL: 404})
        self.assertEqual(job.state, S.DONE)
        self.assertIn("no cover found", job.result["warnings"])
        self.assertIsNone(job.result["cover"])

    def test_a_crashing_optional_stage_does_not_fail_the_job(self):
        class Boom(FakeResolver):
            def resolve(self, query, use_cache=True):
                raise RuntimeError("provider exploded")

        (job,) = self.run_jobs(TEXT, resolver=Boom())
        self.assertEqual(job.state, S.DONE)
        self.assertTrue(any("lyrics failed: provider exploded" in w for w in job.result["warnings"]))

    def test_m4a_has_no_sylt_but_keeps_the_lyrics_text(self):
        from app.core.tagger.files import handler_for

        with tempfile.TemporaryDirectory() as d:
            m4a = Path(d) / "x.m4a"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=22050:cl=mono", "-t", "1", "-c:a", "aac", str(m4a)], check=True)
            data = m4a.read_bytes()

        def script(options, url):
            vid = url.split("v=")[-1]
            out = yd_work(options) / f"{vid}.m4a"
            out.write_bytes(data)
            return {"id": vid, "duration": 244, "requested_downloads": [{"filepath": str(out)}]}

        (job,) = self.run_jobs(TEXT, script=script, format="m4a")
        self.assertEqual(job.state, S.DONE, job.error)
        tags = handler_for(job.result["path"]).read(job.result["path"])
        self.assertEqual(tags.title, "Senbonzakura")
        self.assertIn("千本桜", tags.lyrics or "")

    def test_failure_to_write_tags_fails_the_job_and_keeps_no_file(self):
        from app.core.tagger.common import TagError
        from app.core.tagger import files

        real = files.handler_for

        def broken(path):
            h = real(path)
            return files.Handler(h.name, h.read, mock.Mock(side_effect=TagError("disk is read-only")), h.synced_lyrics, h.artist_picture)

        with mock.patch.object(files, "handler_for", broken):
            (job,) = self.run_jobs(TEXT)
        self.assertEqual((job.state, job.error_kind), (S.FAILED, "tags"))
        self.assertIn("read-only", job.error)
        self.assertEqual(list(self.out.glob("*.mp3")), [])
        self.assertFalse((self.out / ".utabako-work").exists())

    def test_cancel_after_the_download_leaves_no_file(self):
        holder = {}
        resolver = FakeResolver(synced_doc(), on_call=lambda: holder["q"].cancel(holder["id"]))
        self.queue = None
        settings = settings_mod.Settings()
        net = FakeNet({COVER_URL: jpeg()})
        svc = pl.build_services(settings, backend=topic_backend(), http=HttpClient(transport=net, intervals={}, retries=0), resolver=resolver,
                                enricher=None, art_store=None, ydl_factory=ydl_factory(ydl_script()), min_interval=0)
        q = qm.JobQueue(self.db, pl.make_pipeline_runner(settings, services=svc), bus=self.bus, max_attempts=1, poll=0.02)
        self.queue = q
        job, _ = q.add(TEXT, {"out": str(self.out)})
        holder.update(q=q, id=job.id)
        q.start()
        self.assertTrue(q.wait_idle(20))
        self.assertEqual(q.get(job.id).state, S.CANCELLED)
        self.assertEqual(list(self.out.glob("*.mp3")), [])
        self.assertFalse((self.out / ".utabako-work").exists())

    def test_uncertain_search_fails_with_candidates_stored(self):
        weak = row("WEAK0000001", "Senbonzakura", ["Someone Else"], 244)
        b = VideoBackend([TOPIC_TRACK], {(TEXT, "songs"): [weak]})
        (job,) = self.run_jobs(TEXT, backend=b)
        self.assertEqual((job.state, job.error_kind), (S.FAILED, "uncertain"))
        self.assertEqual(job.result["extra"]["candidates"][0]["video_id"], "WEAK0000001")
        self.assertEqual(self.factory.calls, [])

    def test_youtube_music_down_is_retried_by_the_queue(self):
        class Down(VideoBackend):
            def search(self, *a, **k):
                raise YtmError("search failed: Connection error")

        (job,) = self.run_jobs(TEXT, backend=Down([], {}))
        self.assertEqual((job.state, job.error_kind), (S.FAILED, "network"))
        self.assertTrue(job.result["retryable"])

    def test_download_error_keeps_its_kind(self):
        def script(options, url):
            raise Exception("ERROR: [youtube] x: Private video. Sign in if you've been granted access")

        (job,) = self.run_jobs(TEXT, script=script)
        self.assertEqual((job.state, job.error_kind), (S.FAILED, "private"))

    def test_two_songs_at_once(self):
        other = row("SECOND00001", "Another Song", ["Kurousa-P"], 200, "Another - Single")
        topic2 = track("SECOND00001", "Another Song", "Kurousa-P", 200, ATV, "Another - Single")
        album2 = {"title": "Another - Single", "type": "Single", "year": "2012", "trackCount": 1, "artists": [{"name": "Kurousa-P"}],
                  "tracks": [{"videoId": "SECOND00001", "title": "Another Song", "trackNumber": 1}]}
        b = topic_backend([topic2], {("Kurousa-P - Another Song", "songs"): [other]})
        b.albums["MPREb_SECOND00001"] = album2
        jobs = self.run_jobs(TEXT, "Kurousa-P - Another Song", backend=b, jobs=2)
        self.assertEqual([j.state for j in jobs], [S.DONE, S.DONE], [j.error for j in jobs])
        self.assertEqual(len(list(self.out.glob("*.mp3"))), 2)

    def test_download_only_jobs_still_use_the_old_runner(self):
        (job,) = self.run_jobs("dQw4w9WgXcQ", mode="download", name="plain")
        self.assertEqual(job.state, S.DONE, job.error)
        self.assertTrue((self.out / "plain.mp3").exists())
        self.assertEqual(self.backend.calls, [])


def run(*argv, patches=()):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        stack.enter_context(contextlib.redirect_stdout(out))
        stack.enter_context(contextlib.redirect_stderr(err))
        code = main(list(argv))
    return code, out.getvalue(), err.getvalue()


def fake_services(backend=None, resolver=None):
    def build(args, settings, cache, ffmpeg_location, js_runtimes):
        return pl.build_services(settings, backend=backend or topic_backend(), http=HttpClient(transport=FakeNet({COVER_URL: jpeg()}), intervals={}, retries=0),
                                 resolver=resolver if resolver is not None else FakeResolver(synced_doc()), enricher=None, art_store=None,
                                 ydl_factory=ydl_factory(ydl_script()), min_interval=0)
    return mock.patch("app.cli.main._pipeline_services", build)


class GetCliTest(TempHome):
    def setUp(self):
        super().setUp()
        self.out = str(Path(self.home) / "music")
        self._p = [mock.patch.object(yd.shutil, "which", lambda name: "/usr/bin/ffmpeg"),
                   mock.patch("app.cli.main._download_tools", lambda s, a=None: (None, None))]
        for p in self._p:
            p.start()

    def tearDown(self):
        for p in self._p:
            p.stop()
        super().tearDown()

    def test_dry_run_shows_the_choice_and_writes_nothing(self):
        with fake_services():
            code, out, _ = run("get", TEXT, "--dry-run", "--out", self.out)
        self.assertEqual(code, 0)
        self.assertIn("[Topic] Senbonzakura", out)
        self.assertIn("Kurousa-P - Senbonzakura.mp3", out)
        self.assertIn("(new", out)
        self.assertFalse(Path(self.out).exists())

    def test_dry_run_weak_result_lists_candidates_and_the_hint(self):
        weak = row("WEAK0000001", "Senbonzakura", ["Someone Else"], 244)
        with fake_services(VideoBackend([TOPIC_TRACK], {(TEXT, "songs"): [weak]})):
            code, out, err = run("get", TEXT, "--dry-run")
        self.assertEqual(code, 1)
        self.assertIn("[uncertain]", err)
        self.assertIn("WEAK0000001", out)
        self.assertIn("--pick WEAK0000001", out)

    def test_playlist_input_is_skipped_with_a_reason(self):
        code, _, err = run("get", "https://www.youtube.com/playlist?list=PLabcdefghijkl")
        self.assertEqual(code, 2)
        self.assertIn("playlist", err)

    def test_pick_and_name_need_one_input(self):
        self.assertEqual(run("get", "a b", "c d", "--pick", "1")[0], 2)
        self.assertEqual(run("get", "a b", "c d", "--name", "x")[0], 2)

    @needs_tools
    def test_get_makes_the_file_and_prints_a_summary(self):
        with fake_services():
            code, out, err = run("get", TEXT, "--out", self.out, "--jobs", "1", "--json", str(Path(self.home) / "r.json"))
        self.assertEqual(code, 0, err)
        self.assertIn("[ OK ] Senbonzakura", out)
        self.assertIn("lyrics: synced, 2 lines", out)
        self.assertIn("cover: 900x900", out)
        self.assertIn("searching", err)
        data = json.loads((Path(self.home) / "r.json").read_text(encoding="utf-8"))
        self.assertEqual(data[0]["state"], "done")
        self.assertTrue(Path(data[0]["result"]["path"]).exists())
        with fake_services():
            code, out, _ = run("get", TEXT, "--out", self.out)
        self.assertEqual(code, 0)
        self.assertIn("[SKIP] already there", out)

    @needs_tools
    def test_failed_job_gives_exit_code_1_and_candidates_when_not_interactive(self):
        weak = row("WEAK0000001", "Senbonzakura", ["Someone Else"], 244)
        with fake_services(VideoBackend([TOPIC_TRACK], {(TEXT, "songs"): [weak]})):
            code, out, err = run("get", TEXT, "--out", self.out, "--attempts", "1")
        self.assertEqual(code, 1)
        self.assertIn("[FAIL]", out)
        self.assertIn("--pick WEAK0000001", out)

    @needs_tools
    def test_interactive_pick_runs_the_chosen_video(self):
        weak = row(TOPIC_ID, "Senbonzakura", ["Someone Else"], 244)
        b = VideoBackend([TOPIC_TRACK], {(TEXT, "songs"): [weak]}, {"MPREb_" + TOPIC_ID: ALBUM})
        with fake_services(b), mock.patch("sys.stdin.isatty", return_value=True), mock.patch("builtins.input", return_value="1"):
            code, out, err = run("get", TEXT, "--out", self.out)
        self.assertEqual(code, 0, err)
        self.assertTrue(list(Path(self.out).glob("*.mp3")))

    @needs_tools
    def test_yes_accepts_the_weak_result(self):
        weak = row(TOPIC_ID, "Senbonzakura", ["Someone Else"], 244)
        b = VideoBackend([TOPIC_TRACK], {(TEXT, "songs"): [weak]}, {"MPREb_" + TOPIC_ID: ALBUM})
        with fake_services(b):
            code, _, err = run("get", TEXT, "--yes", "--out", self.out)
        self.assertEqual(code, 0, err)

    @needs_tools
    def test_queue_add_takes_a_song_name_and_run_uses_the_pipeline(self):
        code, out, _ = run("queue", "add", TEXT, "--out", self.out)
        self.assertEqual(code, 0)
        self.assertIn("added", out)
        svc = pl.build_services(settings_mod.Settings(), backend=topic_backend(), http=HttpClient(transport=FakeNet({COVER_URL: jpeg()}), intervals={}, retries=0),
                                resolver=FakeResolver(synced_doc()), enricher=None, art_store=None, ydl_factory=ydl_factory(ydl_script()), min_interval=0)
        real = pl.make_pipeline_runner
        with mock.patch.object(pl, "make_pipeline_runner", lambda settings, **kw: real(settings, services=svc)):
            code, _, err = run("queue", "run", "--jobs", "1")
        self.assertEqual(code, 0, err)
        self.assertIn("done 1", err)
        self.assertTrue(list(Path(self.out).glob("*.mp3")))

    def test_queue_add_refuses_a_playlist_but_not_a_name(self):
        code, _, err = run("queue", "add", "https://www.youtube.com/playlist?list=PLabcdefghijkl", "千本桜 黒うさP")
        self.assertEqual(code, 1)
        self.assertIn("playlist", err)
        self.assertIn("1", run("queue", "status")[1])


if __name__ == "__main__":
    unittest.main()
