import contextlib
import http.server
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
from app.core.download import ytdlp as yd
from app.core.events import EventBus, JobProgress
from tests.helpers import TempHome

VID = "dQw4w9WgXcQ"
HAS_YTDLP = importlib.util.find_spec("yt_dlp") is not None
HAS_FFMPEG = shutil.which("ffmpeg") is not None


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


def make_factory(script):
    calls = []

    def factory(options):
        return FakeYdl(options, script, calls)

    factory.calls = calls
    return factory


def work_dir_of(options) -> Path:
    return Path(options["outtmpl"]["default"]).parent


def good_script(ext="mp3", chunks=(10, 50, 100), data=b"audio-bytes"):
    def script(options, url):
        for pct in chunks:
            for hook in options["progress_hooks"]:
                hook({"status": "downloading", "downloaded_bytes": pct * 10, "total_bytes": 1000, "speed": 2048.0, "eta": 3,
                      "info_dict": {"acodec": "opus", "abr": 130.0}})
        for hook in options["progress_hooks"]:
            hook({"status": "finished", "downloaded_bytes": 1000})
        for hook in options["postprocessor_hooks"]:
            hook({"status": "started", "postprocessor": "ExtractAudio"})
        out = work_dir_of(options) / f"{VID}.{ext}"
        out.write_bytes(data)
        for hook in options["postprocessor_hooks"]:
            hook({"status": "finished", "postprocessor": "ExtractAudio"})
        return {"id": VID, "title": "Never Gonna", "uploader": "Rick", "duration": 213, "requested_downloads": [{"filepath": str(out), "acodec": "mp3"}]}

    return script


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.dest = Path(self.tmp) / "music"
        patcher = mock.patch.object(yd.shutil, "which", lambda name: "/usr/bin/ffmpeg")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def run_dl(self, script=None, **kw):
        factory = make_factory(script or good_script())
        kw.setdefault("min_interval", 0)
        return yd.download_audio(VID, self.dest, ydl_factory=factory, **kw), factory

    def leftovers(self):
        return sorted(p.name for p in self.dest.rglob("*") if p.is_file()) if self.dest.exists() else []


class SourceUrlTest(unittest.TestCase):
    def test_id(self):
        self.assertEqual(yd.source_url(VID), (f"https://www.youtube.com/watch?v={VID}", VID))

    def test_links_are_cleaned(self):
        for link in (f"https://music.youtube.com/watch?v={VID}&list=PLabc&si=zzz", f"https://youtu.be/{VID}?t=30",
                     f"https://www.youtube.com/shorts/{VID}"):
            self.assertEqual(yd.source_url(link), (f"https://www.youtube.com/watch?v={VID}", VID), link)

    def test_bad_input(self):
        for bad in ("", "senbonzakura", "https://example.com/a.mp3", "https://www.youtube.com/playlist?list=PLabcdefgh"):
            with self.assertRaises(ValueError, msg=bad):
                yd.source_url(bad)

    def test_any_url_only_when_allowed(self):
        self.assertEqual(yd.source_url("http://127.0.0.1:1/a.ogg", allow_any_url=True), ("http://127.0.0.1:1/a.ogg", None))


class NamesTest(unittest.TestCase):
    def test_forbidden_characters_become_lookalikes(self):
        self.assertEqual(yd.safe_filename('AC/DC: Who? "Live" <1>*|\\'), "AC／DC： Who？ ＂Live＂ ＜1＞＊｜＼")

    def test_trailing_dots_spaces_and_control(self):
        self.assertEqual(yd.safe_filename("  Song...  "), "Song")
        self.assertEqual(yd.safe_filename("a\x00b\tc\n d"), "ab c d")

    def test_reserved_and_empty(self):
        self.assertEqual(yd.safe_filename("CON"), "_CON")
        self.assertEqual(yd.safe_filename("nul.txt"), "_nul.txt")
        self.assertEqual(yd.safe_filename(" ... "), "track")
        self.assertEqual(yd.safe_filename(""), "track")

    def test_japanese_is_kept_and_length_limited(self):
        self.assertEqual(yd.safe_filename("千本桜"), "千本桜")
        self.assertEqual(len(yd.safe_filename("あ" * 400, 100)), 100)

    def test_build_stem(self):
        self.assertEqual(yd.build_stem(["Kurousa-P", "Hatsune Miku"], "Senbonzakura"), "Kurousa-P, Hatsune Miku - Senbonzakura")
        self.assertEqual(yd.build_stem("Kurousa-P", "千本桜"), "Kurousa-P - 千本桜")
        self.assertEqual(yd.build_stem([], "Only Title"), "Only Title")
        self.assertEqual(yd.build_stem(None, None), "track")

    def test_unique_path(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.mp3"
            self.assertEqual(yd.unique_path(p), p)
            p.write_bytes(b"x")
            self.assertEqual(yd.unique_path(p).name, "a (2).mp3")
            (Path(d) / "a (2).mp3").write_bytes(b"x")
            self.assertEqual(yd.unique_path(p).name, "a (3).mp3")


class ClassifyTest(unittest.TestCase):
    def kind(self, text):
        return yd.classify_error(text)[0]

    def test_known_messages(self):
        cases = {
            "ERROR: [youtube] abc: Private video. Sign in if you've been granted access to this video": "private",
            "ERROR: [youtube] abc: Video unavailable": "unavailable",
            "ERROR: [youtube] abc: Video unavailable. This video has been removed by the uploader": "unavailable",
            "ERROR: [youtube] abc: Sign in to confirm your age. This video may be inappropriate for some users.": "age",
            "ERROR: [youtube] abc: The uploader has not made this video available in your country": "region",
            "ERROR: [youtube] abc: Sign in to confirm you’re not a bot. Use --cookies-from-browser": "bot_check",
            "ERROR: [youtube] abc: Premieres in 2 hours": "upcoming",
            "ERROR: Postprocessing: ffprobe and ffmpeg not found. Please install or provide the path using --ffmpeg-location": "ffmpeg",
            "ERROR: unable to download video data: HTTP Error 403: Forbidden": "blocked",
            "ERROR: unable to download video data: HTTP Error 429: Too Many Requests": "rate_limit",
            "ERROR: [youtube] abc: Unable to download webpage: <urlopen error [Errno 11001] getaddrinfo failed>": "network",
            "ERROR: [youtube] abc: Requested format is not available. Use --list-formats for a list of available formats": "format",
            "ERROR: [Errno 28] No space left on device": "disk",
            "ERROR: [youtube] abc: No supported JavaScript runtime could be found": "js_runtime",
            "ERROR: Unsupported URL: https://example.com/x": "bad_input",
        }
        for text, kind in cases.items():
            self.assertEqual(self.kind(text), kind, text)

    def test_unknown_keeps_its_first_line(self):
        kind, message = yd.classify_error("ERROR: something odd happened\nsecond line")
        self.assertEqual((kind, message), ("other", "something odd happened"))

    def test_ansi_codes_are_ignored(self):
        self.assertEqual(self.kind("\x1b[0;31mERROR:\x1b[0m [youtube] abc: Private video"), "private")

    def test_empty(self):
        self.assertEqual(yd.classify_error("")[0], "other")

    def test_retryable(self):
        self.assertTrue(yd.DownloadError("network", "x").retryable)
        self.assertTrue(yd.DownloadError("rate_limit", "x").retryable)
        self.assertFalse(yd.DownloadError("private", "x").retryable)
        self.assertFalse(yd.DownloadCancelled().retryable)


class OptionsTest(unittest.TestCase):
    def test_mp3_options_include_step_4_1_and_paths(self):
        opts = yd.build_options("mp3", Path("/w"), None, retries=5, timeout=9)
        self.assertEqual(opts["postprocessors"][0]["preferredcodec"], "mp3")
        self.assertEqual(opts["postprocessors"][0]["preferredquality"], "320")
        self.assertTrue(opts["noplaylist"])
        self.assertTrue(opts["outtmpl"]["default"].endswith("%(id)s.%(ext)s"))
        self.assertEqual((opts["retries"], opts["fragment_retries"], opts["socket_timeout"]), (5, 5, 9.0))
        self.assertNotIn("ffmpeg_location", opts)

    def test_m4a_and_unknown_format(self):
        self.assertEqual(yd.build_options("m4a", Path("/w"))["postprocessors"][0]["preferredcodec"], "m4a")
        self.assertEqual(yd.build_options("ogg", Path("/w"))["postprocessors"][0]["preferredcodec"], "mp3")

    def test_hooks_and_ffmpeg_location(self):
        tracker = yd._Tracker(None, None, None, None, 0)
        opts = yd.build_options("mp3", Path("/w"), tracker, ffmpeg_location="C:/ff")
        self.assertEqual(opts["ffmpeg_location"], "C:/ff")
        self.assertEqual(len(opts["progress_hooks"]), 1)
        self.assertEqual(len(opts["postprocessor_hooks"]), 1)


class DownloadTest(Base):
    def test_success_moves_the_file_and_cleans_up(self):
        res, factory = self.run_dl(stem="Rick - Never Gonna")
        self.assertEqual(Path(res.path), self.dest / "Rick - Never Gonna.mp3")
        self.assertEqual(Path(res.path).read_bytes(), b"audio-bytes")
        self.assertEqual(self.leftovers(), ["Rick - Never Gonna.mp3"])
        self.assertFalse((self.dest / yd.WORK_DIR_NAME).exists())
        self.assertEqual(factory.calls, [f"https://www.youtube.com/watch?v={VID}"])
        self.assertEqual((res.video_id, res.title, res.uploader, res.duration, res.size), (VID, "Never Gonna", "Rick", 213, 11))
        self.assertEqual((res.source_codec, res.source_bitrate, res.audio_format), ("opus", 130.0, "mp3"))
        self.assertFalse(res.skipped)

    def test_default_name_is_the_video_id_and_m4a(self):
        res, _ = self.run_dl(good_script("m4a"), audio_format="m4a")
        self.assertEqual(Path(res.path).name, f"{VID}.m4a")

    def test_unsafe_stem_is_cleaned(self):
        res, _ = self.run_dl(stem="AC/DC: Who?")
        self.assertEqual(Path(res.path).name, "AC／DC： Who？.mp3")

    def test_progress_stages_in_order(self):
        seen = []
        self.run_dl(on_progress=seen.append)
        stages = [p.stage for p in seen]
        self.assertEqual(stages[0], "starting")
        self.assertEqual(stages[-1], "done")
        self.assertEqual(stages.count("converting"), 1)
        self.assertLess(stages.index("downloading"), stages.index("converting"))
        percents = [p.percent for p in seen if p.stage == "downloading"]
        self.assertEqual(percents, sorted(percents))
        self.assertEqual(percents[-1], 100.0)
        first = next(p for p in seen if p.stage == "downloading")
        self.assertEqual((first.percent, first.total, first.speed, first.eta), (10.0, 1000, 2048.0, 3))

    def test_progress_is_throttled(self):
        def script(options, url):
            for n in range(200):
                options["progress_hooks"][0]({"status": "downloading", "downloaded_bytes": n, "total_bytes": 1000})
            (work_dir_of(options) / f"{VID}.mp3").write_bytes(b"x")
            return {"id": VID}

        seen = []
        yd.download_audio(VID, self.dest, ydl_factory=make_factory(script), on_progress=seen.append, min_interval=60)
        self.assertEqual([p.stage for p in seen], ["starting", "downloading", "done"])

    def test_unknown_total_gives_no_percent(self):
        def script(options, url):
            options["progress_hooks"][0]({"status": "downloading", "downloaded_bytes": 500})
            (work_dir_of(options) / f"{VID}.mp3").write_bytes(b"x")
            return {"id": VID}

        seen = []
        yd.download_audio(VID, self.dest, ydl_factory=make_factory(script), on_progress=seen.append, min_interval=0)
        dl = next(p for p in seen if p.stage == "downloading")
        self.assertIsNone(dl.percent)
        self.assertEqual(dl.downloaded, 500)

    def test_broken_progress_callback_does_not_break_the_download(self):
        def bad(_p):
            raise RuntimeError("listener bug")

        with self.assertLogs("app.core.download.ytdlp", "ERROR"):
            res, _ = self.run_dl(on_progress=bad)
        self.assertTrue(Path(res.path).exists())

    def test_events_on_the_bus(self):
        bus, got = EventBus(), []
        bus.subscribe(got.append, JobProgress)
        self.run_dl(bus=bus, job_id=7)
        self.assertTrue(got)
        self.assertTrue(all(e.job_id == 7 for e in got))
        self.assertEqual(got[-1].stage, "done")
        self.assertEqual(got[-1].percent, 100.0)

    def test_no_bus_event_without_job_id(self):
        bus, got = EventBus(), []
        bus.subscribe(got.append)
        self.run_dl(bus=bus)
        self.assertEqual(got, [])


class ExistingFileTest(Base):
    def setUp(self):
        super().setUp()
        self.dest.mkdir(parents=True)
        (self.dest / "Song.mp3").write_bytes(b"old")

    def test_rename(self):
        res, _ = self.run_dl(stem="Song")
        self.assertEqual(Path(res.path).name, "Song (2).mp3")
        self.assertEqual((self.dest / "Song.mp3").read_bytes(), b"old")

    def test_overwrite(self):
        res, _ = self.run_dl(stem="Song", on_exists="overwrite")
        self.assertEqual(Path(res.path).name, "Song.mp3")
        self.assertEqual((self.dest / "Song.mp3").read_bytes(), b"audio-bytes")
        self.assertEqual(self.leftovers(), ["Song.mp3"])

    def test_skip_needs_no_network(self):
        res, factory = self.run_dl(stem="Song", on_exists="skip")
        self.assertTrue(res.skipped)
        self.assertEqual(Path(res.path).name, "Song.mp3")
        self.assertEqual(factory.calls, [])

    def test_skip_downloads_when_there_is_no_file(self):
        res, factory = self.run_dl(stem="Other", on_exists="skip")
        self.assertFalse(res.skipped)
        self.assertEqual(len(factory.calls), 1)

    def test_bad_policy(self):
        with self.assertRaises(ValueError):
            self.run_dl(on_exists="ask")


class CancelTest(Base):
    def test_cancel_before_start_makes_no_request(self):
        ev = threading.Event()
        ev.set()
        factory = make_factory(good_script())
        with self.assertRaises(yd.DownloadCancelled):
            yd.download_audio(VID, self.dest, ydl_factory=factory, cancel=ev)
        self.assertEqual(factory.calls, [])
        self.assertEqual(self.leftovers(), [])

    def test_cancel_in_the_download_phase_leaves_nothing(self):
        ev = threading.Event()

        def script(options, url):
            (work_dir_of(options) / f"{VID}.webm.part").write_bytes(b"half")
            options["progress_hooks"][0]({"status": "downloading", "downloaded_bytes": 1, "total_bytes": 10})
            ev.set()
            options["progress_hooks"][0]({"status": "downloading", "downloaded_bytes": 2, "total_bytes": 10})
            self.fail("the hook must have stopped the download")

        with self.assertRaises(yd.DownloadCancelled) as cm:
            yd.download_audio(VID, self.dest, ydl_factory=make_factory(script), cancel=ev, min_interval=0)
        self.assertEqual(cm.exception.kind, "cancelled")
        self.assertEqual(self.leftovers(), [])
        self.assertFalse((self.dest / yd.WORK_DIR_NAME).exists())

    def test_cancel_before_the_conversion(self):
        ev = threading.Event()

        def script(options, url):
            ev.set()
            options["postprocessor_hooks"][0]({"status": "started", "postprocessor": "ExtractAudio"})
            self.fail("ffmpeg must not start after a cancel")

        with self.assertRaises(yd.DownloadCancelled):
            yd.download_audio(VID, self.dest, ydl_factory=make_factory(script), cancel=ev)
        self.assertEqual(self.leftovers(), [])

    def test_cancel_during_the_page_read_is_seen_afterwards(self):
        ev = threading.Event()

        def script(options, url):
            ev.set()
            (work_dir_of(options) / f"{VID}.mp3").write_bytes(b"x")
            return {"id": VID}

        with self.assertRaises(yd.DownloadCancelled):
            yd.download_audio(VID, self.dest, ydl_factory=make_factory(script), cancel=ev)
        self.assertEqual(self.leftovers(), [])

    def test_an_error_after_cancel_counts_as_cancel(self):
        ev = threading.Event()

        def script(options, url):
            ev.set()
            raise RuntimeError("ERROR: the hook error got wrapped")

        with self.assertRaises(yd.DownloadCancelled):
            yd.download_audio(VID, self.dest, ydl_factory=make_factory(script), cancel=ev)

    def test_other_downloads_keep_their_work_folder(self):
        other = self.dest / yd.WORK_DIR_NAME / "someone-else"
        other.mkdir(parents=True)
        (other / "x.part").write_bytes(b"x")
        self.run_dl()
        self.assertTrue((other / "x.part").exists())


class FailureTest(Base):
    def test_yt_dlp_error_is_classified_and_cleaned(self):
        def script(options, url):
            (work_dir_of(options) / "junk.part").write_bytes(b"x")
            raise RuntimeError("ERROR: [youtube] dQw4w9WgXcQ: Private video. Sign in if you've been granted access")

        with self.assertRaises(yd.DownloadError) as cm:
            yd.download_audio(VID, self.dest, ydl_factory=make_factory(script))
        self.assertEqual(cm.exception.kind, "private")
        self.assertIn("private", cm.exception.message.lower())
        self.assertIn("Private video", cm.exception.detail)
        self.assertEqual(self.leftovers(), [])

    def test_network_error_is_retryable(self):
        def script(options, url):
            raise RuntimeError("ERROR: [youtube] x: Unable to download webpage: getaddrinfo failed")

        with self.assertRaises(yd.DownloadError) as cm:
            yd.download_audio(VID, self.dest, ydl_factory=make_factory(script))
        self.assertTrue(cm.exception.retryable)

    def test_no_output_file(self):
        with self.assertRaises(yd.DownloadError) as cm:
            yd.download_audio(VID, self.dest, ydl_factory=make_factory(lambda o, u: {"id": VID}))
        self.assertEqual(cm.exception.kind, "other")
        self.assertEqual(self.leftovers(), [])

    def test_empty_output_file(self):
        def script(options, url):
            (work_dir_of(options) / f"{VID}.mp3").write_bytes(b"")
            return {"id": VID}

        with self.assertRaises(yd.DownloadError):
            yd.download_audio(VID, self.dest, ydl_factory=make_factory(script))

    def test_missing_ffmpeg_stops_before_any_request(self):
        factory = make_factory(good_script())
        with mock.patch.object(yd.shutil, "which", lambda name: None):
            with self.assertRaises(yd.DownloadError) as cm:
                yd.download_audio(VID, self.dest, ydl_factory=factory)
        self.assertEqual(cm.exception.kind, "ffmpeg")
        self.assertEqual(factory.calls, [])

    def test_ffmpeg_location_must_exist(self):
        with self.assertRaises(yd.DownloadError) as cm:
            yd.download_audio(VID, self.dest, ydl_factory=make_factory(good_script()), ffmpeg_location=str(Path(self.tmp) / "nope"))
        self.assertEqual(cm.exception.kind, "ffmpeg")

    def test_ffmpeg_location_is_passed_on(self):
        seen = {}

        def script(options, url):
            seen.update(options)
            return good_script()(options, url)

        yd.download_audio(VID, self.dest, ydl_factory=make_factory(script), ffmpeg_location=self.tmp)
        self.assertEqual(seen["ffmpeg_location"], self.tmp)

    def test_bad_source(self):
        with self.assertRaises(ValueError):
            yd.download_audio("not a link", self.dest, ydl_factory=make_factory(good_script()))
        self.assertFalse(self.dest.exists())

    def test_playlist_answer_takes_the_first_entry(self):
        def script(options, url):
            out = good_script()(options, url)
            return {"entries": [None, out]}

        res, _ = self.run_dl(script)
        self.assertEqual(res.title, "Never Gonna")

    def test_ytdlp_missing_is_a_clear_error(self):
        with mock.patch.dict("sys.modules", {"yt_dlp": None}):
            with self.assertRaises(yd.DownloadError) as cm:
                yd.download_audio(VID, self.dest)
        self.assertEqual(cm.exception.kind, "missing")
        self.assertIn("pip install yt-dlp", cm.exception.message)
        self.assertEqual(self.leftovers(), [])


class FormatProgressTest(unittest.TestCase):
    def test_lines(self):
        p = yd.DownloadProgress("downloading", 34.25, 10, 100, 2 * 1024 * 1024, 72)
        self.assertEqual(yd.format_progress(p), "downloading   34.2%  2.0 MB/s  eta 1:12")
        self.assertEqual(yd.format_progress(yd.DownloadProgress("converting", None, message="ffmpeg")), "converting  ffmpeg")


class CliTest(TempHome):
    def run_cli(self, *argv, factory=None):
        out, err = io.StringIO(), io.StringIO()
        patches = [mock.patch.object(yd.shutil, "which", lambda name: "/usr/bin/ffmpeg")]
        if factory is not None:
            patches.append(mock.patch.object(yd, "_default_factory", factory))
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_download_saves_and_reports(self):
        dest = Path(self.home) / "out"
        j = Path(self.home) / "r.json"
        code, out, err = self.run_cli("download", VID, "--out", str(dest), "--name", "Rick - Song", "--json", str(j), factory=make_factory(good_script()))
        self.assertEqual(code, 0, err)
        self.assertTrue((dest / "Rick - Song.mp3").exists())
        self.assertIn("saved:", out)
        self.assertIn("source opus 130 kbps", out)
        self.assertEqual(json.loads(j.read_text(encoding="utf-8"))["video_id"], VID)

    def test_format_comes_from_the_setting(self):
        main(["settings", "set", "audio_format", "m4a"])
        dest = Path(self.home) / "out"
        code, out, _ = self.run_cli("download", VID, "--out", str(dest), factory=make_factory(good_script("m4a")))
        self.assertEqual(code, 0)
        self.assertTrue((dest / f"{VID}.m4a").exists())

    def test_bad_link(self):
        code, _, err = self.run_cli("download", "just words", factory=make_factory(good_script()))
        self.assertEqual(code, 1)
        self.assertIn("error:", err)

    def test_error_exit_code_and_message(self):
        def script(options, url):
            raise RuntimeError("ERROR: [youtube] x: Video unavailable")

        code, _, err = self.run_cli("download", VID, "--out", str(Path(self.home) / "o"), factory=make_factory(script))
        self.assertEqual(code, 1)
        self.assertIn("error [unavailable]", err)

    def test_retryable_hint(self):
        def script(options, url):
            raise RuntimeError("ERROR: HTTP Error 429: Too Many Requests")

        code, _, err = self.run_cli("download", VID, "--out", str(Path(self.home) / "o"), factory=make_factory(script))
        self.assertEqual(code, 1)
        self.assertIn("can be retried", err)

    def test_cancel_exit_code(self):
        def script(options, url):
            time.sleep(0.4)
            options["progress_hooks"][0]({"status": "downloading", "downloaded_bytes": 1, "total_bytes": 2})
            self.fail("should have been cancelled")

        code, _, err = self.run_cli("download", VID, "--out", str(Path(self.home) / "o"), "--cancel-after", "0.05", factory=make_factory(script))
        self.assertEqual(code, 3)
        self.assertIn("cancelled", err)

    def test_skip_existing(self):
        dest = Path(self.home) / "out"
        dest.mkdir()
        (dest / f"{VID}.mp3").write_bytes(b"x")
        code, out, _ = self.run_cli("download", VID, "--out", str(dest), "--exists", "skip", factory=make_factory(good_script()))
        self.assertEqual(code, 0)
        self.assertIn("skipped", out)


class _Handler(http.server.BaseHTTPRequestHandler):
    payload = b""
    slow = False

    def log_message(self, *args):
        pass

    def do_HEAD(self):
        self._headers()

    def do_GET(self):
        self._headers()
        try:
            for i in range(0, len(self.payload), 4096):
                self.wfile.write(self.payload[i:i + 4096])
                self.wfile.flush()
                if self.slow:
                    time.sleep(0.05)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _headers(self):
        self.send_response(200)
        self.send_header("Content-Type", "audio/ogg")
        self.send_header("Content-Length", str(len(self.payload)))
        self.end_headers()


@unittest.skipUnless(HAS_YTDLP and HAS_FFMPEG, "needs yt-dlp and ffmpeg")
class RealYtDlpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        src = Path(cls.tmp) / "tone.ogg"
        try:
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "anoisesrc=d=25:c=pink:r=44100", "-ac", "2",
                            "-c:a", "libvorbis", "-q:a", "6", str(src)], check=True, timeout=60)
        except (subprocess.SubprocessError, OSError) as exc:
            shutil.rmtree(cls.tmp, True)
            raise unittest.SkipTest(f"ffmpeg cannot make the test tone: {exc}")
        _Handler.payload = src.read_bytes()
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/tone.ogg"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(cls.tmp, True)

    def setUp(self):
        _Handler.slow = False
        self.dest = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dest, True)

    def test_mp3_and_m4a_are_really_converted(self):
        for fmt, magic in (("mp3", None), ("m4a", b"ftyp")):
            seen = []
            res = yd.download_audio(self.url, self.dest, stem=f"real {fmt}", audio_format=fmt, allow_any_url=True,
                                    on_progress=lambda p: seen.append(p.stage), min_interval=0)
            data = Path(res.path).read_bytes()
            self.assertGreater(len(data), 10_000)
            self.assertEqual(Path(res.path).suffix, f".{fmt}")
            if magic:
                self.assertEqual(data[4:8], magic)
            else:
                self.assertTrue(data[:3] == b"ID3" or data[0] == 0xFF, data[:4])
            self.assertEqual(seen[0], "starting")
            self.assertEqual(seen[-1], "done")
            self.assertIn("downloading", seen)
            self.assertIn("converting", seen)
        self.assertEqual(sorted(p.name for p in self.dest.iterdir()), ["real m4a.m4a", "real mp3.mp3"])

    def test_cancel_stops_a_real_download_and_leaves_no_file(self):
        _Handler.slow = True
        ev = threading.Event()

        def on_progress(p):
            if p.stage == "downloading" and (p.downloaded or 0) > 0:
                ev.set()

        t0 = time.monotonic()
        with self.assertRaises(yd.DownloadCancelled):
            yd.download_audio(self.url, self.dest, stem="x", allow_any_url=True, on_progress=on_progress, cancel=ev, min_interval=0)
        self.assertLess(time.monotonic() - t0, 20)
        self.assertEqual(list(self.dest.rglob("*")), [])

    def test_unreachable_server_is_a_classified_error(self):
        with self.assertRaises(yd.DownloadError) as cm:
            yd.download_audio("http://127.0.0.1:9/none.ogg", self.dest, allow_any_url=True, retries=0, timeout=3)
        self.assertIn(cm.exception.kind, ("network", "other"))
        self.assertEqual(list(self.dest.rglob("*")), [])


if __name__ == "__main__":
    unittest.main()
