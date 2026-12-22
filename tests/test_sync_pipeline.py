import contextlib
import hashlib
import http.server
import io
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from app.cli.main import main
from app.core import pipeline as pl
from app.core import settings as settings_mod
from app.core.download.ytdlp import DownloadCancelled
from app.core.models import LyricLine, LyricsDoc
from app.core.sync import apply, models, scoring
from app.core.sync import stable_ts as st
from app.core.sync.client import SyncError, SyncWorker
from app.core.sync.engines import Cancelled, EngineContext, EngineError
from app.core.sync.protocol import AlignedLine, AlignResult
from tests.helpers import TempHome
from tests.test_pipeline import S, TEXT, Env, FakeResolver, needs_tools, real_mp3, synced_doc, topic_backend, track, ATV, row, ALBUM, TOPIC_ID


def plain_doc(lines=("千本桜 夜ニ紛レ", "君ノ声モ届カナイ", "萬世一系"), romaji=True):
    return LyricsDoc([LyricLine(None, t, f"romaji {i}" if romaji else None) for i, t in enumerate(lines)], synced=False, source="wiki", language="ja")


def result_for(lines, placed=None, score=0.9, engine="stable-ts", duration=120.0, step=10.0):
    placed = set(range(len(lines))) if placed is None else set(placed)
    out = [AlignedLine(i, i * step if i in placed else None, i * step + step * 0.8 if i in placed else None, score if i in placed else None)
           for i in range(len(lines))]
    return AlignResult(out, None, engine, "base", duration, 1.5, 300.0, ["note from engine"])


class FakeAligner:

    def __init__(self, make=None, error=None, delay=0.0):
        self.make, self.error, self.delay, self.calls = make, error, delay, []
        self.running = self.peak = 0
        self.lock = threading.Lock()

    def __call__(self, request, **kw):
        with self.lock:
            self.calls.append((request, kw))
            self.running += 1
            self.peak = max(self.peak, self.running)
        try:
            time.sleep(self.delay)
            if self.error:
                raise self.error
            return (self.make or (lambda r: result_for(r.lines)))(request)
        finally:
            with self.lock:
                self.running -= 1


class ModelsTest(unittest.TestCase):
    def test_names_and_aliases(self):
        self.assertEqual(models.canonical(" Large-V3 "), "large")
        self.assertEqual(models.SPECS["large"].file, "large-v3.pt")
        with self.assertRaisesRegex(ValueError, "unknown model"):
            models.canonical("huge")

    def test_recommendation_follows_memory(self):
        r = models.recommend
        self.assertEqual([r(2), r(4), r(7.9), r(8), r(15.9), r(16), r(64)], ["tiny", "base", "base", "small", "small", "small", "small"])
        self.assertEqual((r(None), r(16, gpu=True), r(8, gpu=True), r(6, gpu=True)), ("base", "medium", "medium", "base"))
        self.assertNotIn("large", {r(x, g) for x in (1, 8, 16, 128) for g in (False, True)})

    def test_resolve_model(self):
        self.assertEqual(models.resolve_model("auto", 6), "base")
        self.assertEqual(models.resolve_model("AUTO", 32), "small")
        self.assertEqual(models.resolve_model("medium", 2), "medium")
        self.assertEqual(models.resolve_model("large-v3"), "large")

    def test_installed_and_delete(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(models.installed(d), [])
            Path(d, "base.pt").write_bytes(b"x" * 2048)
            Path(d, "small.pt.part").write_bytes(b"y" * 100)
            Path(d, "other.bin").write_bytes(b"z")
            self.assertEqual([(m.name, m.size) for m in models.installed(d)], [("base", 2048)])
            self.assertTrue(models.is_installed(d, "base"))
            self.assertEqual(models.delete(d, "base"), 2048)
            self.assertEqual(models.delete(d, "small"), 100)
            self.assertEqual(models.delete(d, "small"), 0)
            self.assertTrue(Path(d, "other.bin").exists())

    def test_ram_is_a_number_or_unknown(self):
        ram = models.total_ram_gb()
        self.assertTrue(ram is None or ram > 0.2)


class _Server:

    def __init__(self, data: bytes, slow: bool = False, served: bytes | None = None):
        self.sha = hashlib.sha256(data).hexdigest()
        body = served if served is not None else data

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                step = 20000 if slow else len(body) or 1
                try:
                    for i in range(0, len(body), step):
                        self.wfile.write(body[i:i + step])
                        self.wfile.flush()
                        if slow:
                            time.sleep(0.05)
                except OSError:
                    pass

            def log_message(self, *a):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def url(self, name="tiny.pt"):
        return f"http://127.0.0.1:{self.httpd.server_address[1]}/{self.sha}/{name}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class StableDownloadTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.events = []
        self.cancel = threading.Event()
        self.ctx = EngineContext(lambda *a: self.events.append(a), self.cancel)

    def engine(self, server):
        fake = mock.Mock(_MODELS={"tiny": server.url("tiny.pt")})
        patch = mock.patch.object(st, "_import", lambda name: fake)
        patch.start()
        self.addCleanup(patch.stop)
        return st.StableTsEngine(object())

    def test_downloads_verifies_and_reports_progress(self):
        data = os.urandom(300_000)
        srv = _Server(data)
        self.addCleanup(srv.close)
        info = self.engine(srv).download("tiny", self.ctx, self.dir)
        self.assertEqual((info["model"], info["size"], info["already"]), ("tiny", 300_000, False))
        self.assertEqual(Path(info["path"]).read_bytes(), data)
        self.assertFalse(Path(self.dir, "tiny.pt.part").exists())
        self.assertEqual(self.events[-1][1], 100.0)
        again = self.engine(srv).download("tiny", self.ctx, self.dir)
        self.assertTrue(again["already"])

    def test_damaged_download_is_refused_and_leaves_nothing(self):
        srv = _Server(b"a" * 5000, served=b"b" * 5000)
        self.addCleanup(srv.close)
        with self.assertRaises(EngineError) as cm:
            self.engine(srv).download("tiny", self.ctx, self.dir)
        self.assertEqual(cm.exception.kind, "model_unavailable")
        self.assertIn("checksum", cm.exception.message)
        self.assertEqual(os.listdir(self.dir), [])

    def test_a_damaged_file_on_disk_is_downloaded_again(self):
        data = os.urandom(10_000)
        srv = _Server(data)
        self.addCleanup(srv.close)
        Path(self.dir, "tiny.pt").write_bytes(b"truncated")
        self.assertFalse(self.engine(srv).download("tiny", self.ctx, self.dir)["already"])
        self.assertEqual(Path(self.dir, "tiny.pt").read_bytes(), data)

    def test_cancel_removes_the_partial_file(self):
        srv = _Server(os.urandom(600_000), slow=True)
        self.addCleanup(srv.close)
        threading.Timer(0.3, self.cancel.set).start()
        with self.assertRaises(Cancelled):
            self.engine(srv).download("tiny", self.ctx, self.dir)
        self.assertEqual(os.listdir(self.dir), [])

    def test_errors(self):
        srv = _Server(b"x")
        self.addCleanup(srv.close)
        eng = self.engine(srv)
        with self.assertRaises(EngineError) as cm:
            eng.download("huge", self.ctx, self.dir)
        self.assertEqual(cm.exception.kind, "bad_input")
        with self.assertRaises(EngineError) as cm:
            eng.download("base", self.ctx, self.dir)
        self.assertEqual(cm.exception.kind, "bad_input")
        srv.close()
        with self.assertRaises(EngineError) as cm:
            self.engine(srv).download("tiny", self.ctx, self.dir)
        self.assertEqual(cm.exception.kind, "model_unavailable")
        with mock.patch.object(st, "_import", side_effect=ImportError("No module named 'whisper'")):
            with self.assertRaises(EngineError) as cm:
                st.StableTsEngine().download("tiny", self.ctx, self.dir)
        self.assertEqual(cm.exception.kind, "unavailable")


class WorkerDownloadTest(unittest.TestCase):
    def test_download_through_a_real_worker_with_progress(self):
        seen = []
        with tempfile.TemporaryDirectory() as d, SyncWorker() as w:
            info = w.download_model("tiny", d, engine="selftest", on_progress=lambda s, p, m: seen.append(p))
            self.assertEqual((info["model"], info["already"]), ("tiny", False))
            self.assertEqual(os.path.getsize(info["path"]), 3_000_000)
            self.assertEqual(seen[-1], 100.0)
            self.assertEqual(os.listdir(d), ["tiny.pt"])

    def test_cancel_a_download_in_the_worker(self):
        ev = threading.Event()
        threading.Timer(0.3, ev.set).start()
        with tempfile.TemporaryDirectory() as d, SyncWorker(kill_grace=2) as w:
            with self.assertRaises(DownloadCancelled):
                w.download_model("tiny", d, engine="selftest", cancel=ev, options={"seconds": 20})
            self.assertEqual(os.listdir(d), [])
            self.assertTrue(w.alive)

    def test_an_engine_without_models(self):
        with SyncWorker() as w:
            with self.assertRaises(SyncError) as cm:
                w.download_model("x", "/tmp/x", engine="nope")
            self.assertEqual(cm.exception.kind, "unknown_engine")


class ScoringTest(unittest.TestCase):
    LINES = ["a b c d e f", "g h i j k l", "m n o p q r", "s t u v w x"]

    def score(self, result, **kw):
        return scoring.score_alignment(self.LINES, result, **kw)

    def test_a_clean_alignment_is_confident(self):
        s = self.score(result_for(self.LINES))
        self.assertGreater(s.confidence, 0.85)
        self.assertFalse(s.needs_review)
        self.assertEqual(s.reasons, [])
        self.assertEqual(s.coverage, 1.0)

    def test_missing_lines_lower_coverage_and_flag_review(self):
        s = self.score(result_for(self.LINES, placed=[0, 1, 2]))
        self.assertEqual(s.coverage, 0.75)
        self.assertTrue(s.needs_review)
        self.assertIn("1 of 4 lines could not be placed", s.reasons[0])
        self.assertLess(self.score(result_for(self.LINES, placed=[0])).confidence, 0.3)

    def test_the_fallback_is_capped_and_flagged(self):
        s = self.score(result_for(self.LINES, engine="stable-ts+fallback"))
        self.assertLessEqual(s.confidence, scoring.FALLBACK_CAP)
        self.assertTrue(s.needs_review)
        self.assertTrue(any("transcript" in r for r in s.reasons))

    def test_times_going_backwards(self):
        r = result_for(self.LINES)
        r.lines[2].start, r.lines[2].end = 1.0, 3.0
        s = self.score(r)
        self.assertTrue(s.needs_review)
        self.assertTrue(any("backwards" in x for x in s.reasons))

    def test_absurd_lengths_and_speed(self):
        r = result_for(self.LINES)
        for l in r.lines:
            l.end = l.start + 0.05
        s = self.score(r)
        self.assertLess(s.plausibility, 0.2)
        self.assertTrue(any("too fast" in x for x in s.reasons))
        self.assertTrue(any("odd length" in x for x in s.reasons))

    def test_lines_outside_the_song_and_long_gaps(self):
        r = result_for(self.LINES, duration=25.0)
        s = self.score(r)
        self.assertTrue(any("outside the song" in x for x in s.reasons))
        r = result_for(self.LINES, step=90.0, duration=400.0)
        self.assertTrue(any("gap" in x for x in self.score(r).reasons))

    def test_scores_default_to_neutral_and_low_scores_are_reported(self):
        none = result_for(self.LINES, score=None)
        self.assertAlmostEqual(self.score(none).line_score, scoring.NEUTRAL_LINE_SCORE)
        low = self.score(result_for(self.LINES, score=0.2))
        self.assertTrue(any("unsure" in x for x in low.reasons))
        self.assertLess(low.confidence, self.score(result_for(self.LINES)).confidence)

    def test_blank_input_and_custom_threshold(self):
        s = scoring.score_alignment(["", " "], AlignResult([]))
        self.assertEqual((s.confidence, s.coverage), (0.0, 0.0))
        good = self.score(result_for(self.LINES))
        self.assertTrue(self.score(result_for(self.LINES), min_confidence=0.99).needs_review or good.confidence >= 0.99)


class ApplyTest(unittest.TestCase):
    def test_times_interpolation_blank_lines_and_extras_kept(self):
        doc = LyricsDoc([LyricLine(None, "a", "A", "tr"), LyricLine(None, "b"), LyricLine(None, ""), LyricLine(None, "c"),
                         LyricLine(None, "d"), LyricLine(None, "e")], source="wiki")
        res = AlignResult([AlignedLine(0, 1.0, 3.0), AlignedLine(1, None), AlignedLine(2, None), AlignedLine(3, 9.0, 10.0),
                           AlignedLine(4, None), AlignedLine(5, None)])
        out, stats = apply.apply_alignment(doc, res, confidence=0.8, label="autosync")
        self.assertEqual([l.t for l in out.lines], [1.0, 5.0, 5.0, 9.0, 13.0, 16.0])
        self.assertEqual((stats.placed, stats.interpolated, stats.blank), (2, 3, 1))
        self.assertEqual((out.synced, out.confidence, out.source), (True, 0.8, "wiki+autosync"))
        self.assertEqual((out.lines[0].romaji, out.lines[0].translation), ("A", "tr"))
        self.assertIsNone(doc.lines[0].t)

    def test_leading_unplaced_lines_and_monotonic_guard(self):
        doc = LyricsDoc([LyricLine(None, x) for x in "abcd"])
        res = AlignResult([AlignedLine(0, None), AlignedLine(1, 10.0, 12.0), AlignedLine(2, 8.0, 9.0), AlignedLine(3, 20.0, 21.0)])
        out, _ = apply.apply_alignment(doc, res)
        ts = [l.t for l in out.lines]
        self.assertEqual(ts, sorted(ts))
        self.assertEqual(ts[0], 7.0)

    def test_blank_line_never_pushes_the_next_line_later(self):
        doc = LyricsDoc([LyricLine(None, "a"), LyricLine(None, ""), LyricLine(None, "b")])
        res = AlignResult([AlignedLine(0, 1.0, 50.0), AlignedLine(2, 4.0, 6.0)])
        out, _ = apply.apply_alignment(doc, res)
        self.assertEqual([l.t for l in out.lines], [1.0, 4.0, 4.0])


class FakeCtx:
    def __init__(self):
        self.cancel = threading.Event()
        self.states, self.reports = [], []

    def set_state(self, s):
        self.states.append(s)

    def report(self, *a, **k):
        self.reports.append(a)


def services(runner, **settings):
    return pl.build_services(settings_mod.Settings(**settings), backend=mock.Mock(), http=mock.Mock(), resolver=None, enricher=None, art_store=None,
                             sync_runner=runner, models_dir="/tmp/models")


class AutoSyncUnitTest(unittest.TestCase):
    def run_sync(self, svc, doc=None, ctx=None):
        warnings, notes = [], []
        out, info = pl.auto_sync(svc, doc or plain_doc(), "/tmp/a.mp3", 120.0, ctx or FakeCtx(), {}, warnings, notes)
        return out, info, warnings, notes

    def test_success_applies_times_and_records_info(self):
        runner = FakeAligner()
        ctx = FakeCtx()
        out, info, warnings, notes = self.run_sync(services(runner), ctx=ctx)
        self.assertTrue(out.synced)
        self.assertEqual([l.t for l in out.lines], [0.0, 10.0, 20.0])
        self.assertEqual((info["used"], info["interpolated"], info["needs_review"]), (True, 0, False))
        self.assertGreater(info["confidence"], 0.8)
        self.assertEqual(warnings, [])
        self.assertIn("sync: note from engine", notes)
        req, kw = runner.calls[0]
        self.assertEqual((req.audio, req.model, req.language, req.options["model_dir"]), ("/tmp/a.mp3", models.resolve_model("auto"), "ja", "/tmp/models"))
        self.assertEqual(kw["timeout"], pl.sync_timeout(120.0))
        self.assertIs(kw["cancel"], ctx.cancel)
        self.assertEqual(ctx.states[0].value, "syncing")

    def test_low_confidence_is_rejected_and_the_lyrics_stay_plain(self):
        runner = FakeAligner(lambda r: result_for(r.lines, placed=[0]))
        doc = plain_doc()
        out, info, warnings, _ = self.run_sync(services(runner), doc)
        self.assertIs(out, doc)
        self.assertFalse(info["used"])
        self.assertIn("rejected", warnings[0])
        self.assertIn("could not be placed", warnings[0])

    def test_middle_confidence_is_kept_but_flagged(self):
        runner = FakeAligner(lambda r: result_for(r.lines, placed=[0, 1]))
        out, info, warnings, _ = self.run_sync(services(runner))
        self.assertTrue(out.synced)
        self.assertEqual((info["used"], info["needs_review"], info["interpolated"]), (True, True, 1))
        self.assertIn("needs review", warnings[0])
        out2, info2, _, _ = self.run_sync(services(runner, sync_min_confidence=0.9))
        self.assertFalse(info2["used"])

    def test_missing_engine_disables_auto_sync_for_the_rest_of_the_run(self):
        runner = FakeAligner(error=SyncError("unavailable", "stable-ts is not installed"))
        svc = services(runner)
        _, info, warnings, _ = self.run_sync(svc)
        self.assertIn("not installed", warnings[0])
        self.assertEqual(len(runner.calls), 1)
        _, info2, warnings2, _ = self.run_sync(svc)
        self.assertEqual(len(runner.calls), 1)
        self.assertIn("skipped", warnings2[0])

    def test_other_failures_are_warnings_that_do_not_disable(self):
        for err in (SyncError("timeout", "took too long"), SyncError("crashed", "worker died"), SyncError("alignment_failed", "nothing placed"), RuntimeError("odd")):
            runner = FakeAligner(error=err)
            svc = services(runner)
            doc = plain_doc()
            out, info, warnings, _ = self.run_sync(svc, doc)
            self.assertIs(out, doc)
            self.assertTrue(warnings and "auto-sync failed" in warnings[0], err)
            self.assertIsNone(svc.sync_disabled)

    def test_cancel_propagates(self):
        with self.assertRaises(DownloadCancelled):
            self.run_sync(services(FakeAligner(error=DownloadCancelled())))

    def test_too_few_lines_are_not_worth_aligning(self):
        runner = FakeAligner()
        out, info, _, _ = self.run_sync(services(runner), LyricsDoc([LyricLine(None, "only one")]))
        self.assertEqual((info["skipped"], runner.calls), ("too few lines", []))

    def test_timeout_scales_with_the_song(self):
        self.assertEqual(pl.sync_timeout(240), 180 + 960)
        self.assertEqual(pl.sync_timeout(100000), 1800)
        self.assertEqual(pl.sync_timeout(None), 180 + 4 * 240)


@needs_tools
class AutoSyncJobTest(Env):
    def job(self, doc, **kw):
        runner = kw.pop("runner", None) or FakeAligner()
        self.aligner = runner
        (job,) = self.run_jobs(TEXT, resolver=FakeResolver(doc), sync_runner=runner, **kw)
        return job

    def test_plain_lyrics_are_synced_embedded_and_written_to_the_txt(self):
        from app.core.tagger.files import handler_for

        job = self.job(plain_doc())
        self.assertEqual(job.state, S.DONE, job.error)
        r = job.result
        self.assertTrue(r["sync"]["used"])
        self.assertEqual((r["lyrics"]["synced"], r["lyrics"]["state"]), (True, "synced"))
        tags = handler_for(r["path"]).read(r["path"])
        self.assertEqual(tags.lyrics_state, "synced")
        self.assertEqual(tags.synced, [("千本桜 夜ニ紛レ", 0), ("romaji 0", 0), ("君ノ声モ届カナイ", 10000), ("romaji 1", 10000),
                                       ("萬世一系", 20000), ("romaji 2", 20000)])
        txt = Path(r["txt_path"]).read_text(encoding="utf-8")
        self.assertIn("00:10", txt)
        self.assertNotIn("the lyrics have no timestamps", " ".join(r["warnings"]))
        states = [e.new for e in self.events if hasattr(e, "new")]
        self.assertEqual(states, ["queued", "downloading", "tagging", "lyrics", "syncing", "embedding", "done"])

    def test_synced_lyrics_from_a_provider_are_not_aligned(self):
        job = self.job(synced_doc())
        self.assertEqual(job.state, S.DONE)
        self.assertEqual(self.aligner.calls, [])
        self.assertIsNone(job.result["sync"])

    def test_no_sync_option_and_setting(self):
        job = self.job(plain_doc(), no_sync=True)
        self.assertEqual(self.aligner.calls, [])
        self.assertIn("the lyrics have no timestamps (plain text)", job.result["warnings"])
        job = self.job(plain_doc(), settings=settings_mod.Settings(auto_sync=False))
        self.assertEqual(self.aligner.calls, [])

    def test_a_rejected_result_leaves_plain_lyrics_and_a_warning_but_a_done_job(self):
        job = self.job(plain_doc(), runner=FakeAligner(lambda r: result_for(r.lines, placed=[0])))
        self.assertEqual(job.state, S.DONE)
        self.assertEqual(job.result["lyrics"]["state"], "plain")
        self.assertTrue(any("rejected" in w for w in job.result["warnings"]))
        self.assertFalse(job.result["sync"]["used"])

    def test_missing_stable_ts_never_fails_the_job(self):
        job = self.job(plain_doc(), runner=FakeAligner(error=SyncError("unavailable", "stable-ts is not installed")))
        self.assertEqual(job.state, S.DONE)
        self.assertTrue(any("auto-sync failed (unavailable)" in w for w in job.result["warnings"]))
        self.assertEqual(job.result["lyrics"]["state"], "plain")

    def test_cancel_during_sync_cancels_the_job_and_leaves_no_file(self):
        job = self.job(plain_doc(), runner=FakeAligner(error=DownloadCancelled()))
        self.assertEqual(job.state, S.CANCELLED)
        self.assertEqual(list(self.out.glob("*.mp3")), [])
        self.assertFalse((self.out / ".utabako-work").exists())

    def test_only_one_whisper_runs_at_a_time(self):
        other = row("SECOND00001", "Another Song", ["Kurousa-P"], 200, "Another - Single")
        topic2 = track("SECOND00001", "Another Song", "Kurousa-P", 200, ATV, "Another - Single")
        album2 = {"title": "Another - Single", "type": "Single", "year": "2012", "trackCount": 1, "artists": [{"name": "Kurousa-P"}],
                  "tracks": [{"videoId": "SECOND00001", "title": "Another Song", "trackNumber": 1}]}
        b = topic_backend([topic2], {("Kurousa-P - Another Song", "songs"): [other]})
        b.albums["MPREb_SECOND00001"] = album2
        runner = FakeAligner(delay=0.25)
        jobs = self.run_jobs(TEXT, "Kurousa-P - Another Song", backend=b, resolver=FakeResolver(plain_doc()), sync_runner=runner, jobs=2)
        self.assertEqual([j.state for j in jobs], [S.DONE, S.DONE], [j.error for j in jobs])
        self.assertEqual((len(runner.calls), runner.peak), (2, 1))


def run_cli(*argv, patches=()):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        stack.enter_context(contextlib.redirect_stdout(out))
        stack.enter_context(contextlib.redirect_stderr(err))
        code = main(list(argv))
    return code, out.getvalue(), err.getvalue()


class ModelsCliTest(TempHome):
    def test_list_shows_the_table_and_the_choice(self):
        code, out, _ = run_cli("sync", "models", "list")
        self.assertEqual(code, 0)
        for name in ("tiny", "base", "small", "medium", "large"):
            self.assertIn(name, out)
        self.assertIn("in use:", out)
        self.assertEqual(run_cli("sync", "models", "recommend")[0], 0)

    def test_download_and_delete(self):
        code, out, err = run_cli("sync", "models", "download", "tiny", "--engine", "selftest")
        self.assertEqual(code, 0, err)
        self.assertIn("downloaded:", out)
        folder = Path(out.split("downloaded: ")[1].split("  (")[0]).parent
        self.assertEqual(os.listdir(folder), ["tiny.pt"])
        _, out, _ = run_cli("sync", "models", "list")
        self.assertIn("3 MB", out)
        code, out, _ = run_cli("sync", "models", "delete", "tiny")
        self.assertIn("freed", out)
        self.assertEqual(os.listdir(folder), [])
        self.assertIn("not on disk", run_cli("sync", "models", "delete", "tiny")[1])
        self.assertEqual(run_cli("sync", "models", "delete", "huge")[0], 2)


@needs_tools
class SyncFileCliTest(TempHome):
    def setUp(self):
        super().setUp()
        self.song = Path(self.home) / "song.mp3"
        self.song.write_bytes(real_mp3())
        self.lyrics = Path(self.home) / "l.txt"
        self.lyrics.write_text("[00:01.00] 千本桜 夜ニ紛レ\n君ノ声モ届カナイ\n\n萬世一系\n", encoding="utf-8")
        self.out = Path(self.home) / "txt"

    def read(self):
        from app.core.tagger.files import handler_for

        return handler_for(str(self.song)).read(str(self.song))

    def test_rewrites_tags_and_txt(self):
        code, out, err = run_cli("sync", "file", str(self.song), "--lyrics", str(self.lyrics), "--engine", "selftest", "--out", str(self.out))
        self.assertEqual(code, 0, err)
        self.assertIn("confidence", err)
        tags = self.read()
        self.assertEqual(tags.lyrics_state, "synced")
        self.assertEqual([t for t, _ in tags.synced if t.strip()], ["千本桜 夜ニ紛レ", "君ノ声モ届カナイ", "萬世一系"])
        txts = list((self.out / "lyrics").glob("*.txt"))
        self.assertEqual(len(txts), 1)
        self.assertIn("00:", txts[0].read_text(encoding="utf-8"))

    def test_dry_run_writes_nothing_and_plain_tag_lyrics_are_used(self):
        from app.core.tagger.common import TagBundle
        from app.core.tagger.files import handler_for

        handler_for(str(self.song)).write(str(self.song), TagBundle(title="T", lyrics="line one\nline two\nline three"))
        code, out, err = run_cli("sync", "file", str(self.song), "--engine", "selftest", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn("line two", out)
        self.assertEqual(self.read().lyrics_state, "plain")
        self.assertEqual(run_cli("sync", "file", str(self.song), "--engine", "selftest")[0], 0)
        self.assertEqual(self.read().lyrics_state, "synced")

    def test_no_lyrics_anywhere(self):
        code, _, err = run_cli("sync", "file", str(self.song), "--engine", "selftest")
        self.assertEqual(code, 2)
        self.assertIn("--lyrics", err)
        self.assertEqual(run_cli("sync", "file", "/no/such.mp3")[0], 1)

    def test_a_poor_result_is_not_written_unless_forced(self):
        poor = lambda request, **kw: result_for(request.lines, placed=[0])
        patch = mock.patch("app.core.sync.client.run_alignment", poor)
        code, _, err = run_cli("sync", "file", str(self.song), "--lyrics", str(self.lyrics), "--out", str(self.out), patches=[patch])
        self.assertEqual(code, 1)
        self.assertIn("not written", err)
        self.assertEqual(self.read().lyrics_state, "none")
        code, _, err = run_cli("sync", "file", str(self.song), "--lyrics", str(self.lyrics), "--out", str(self.out), "--force", patches=[patch])
        self.assertEqual(code, 0, err)
        self.assertEqual(self.read().lyrics_state, "synced")


if __name__ == "__main__":
    unittest.main()
