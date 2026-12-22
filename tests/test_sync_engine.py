import io
import os
import sys
import tempfile
import threading
import unittest
import warnings
from unittest import mock

from app.cli.main import main
from app.core.download.ytdlp import DownloadError
from app.core.sync import matching as mt
from app.core.sync import stable_ts as st
from app.core.sync.client import SyncError, SyncWorker
from app.core.sync.engines import Cancelled, EngineContext, EngineError
from app.core.sync.protocol import AlignedLine, AlignRequest
from tests.helpers import TempHome

JA = ["千本桜 夜ニ紛レ", "君ノ声モ届カナイ", "", "萬世一系"]


class W:
    def __init__(self, word, start, end, probability=None):
        self.word, self.start, self.end, self.probability = word, start, end, probability


class Seg:
    def __init__(self, text, words, start=None, end=None):
        self.text, self.words = text, words
        self.start = start if start is not None else (words[0].start if words else 0.0)
        self.end = end if end is not None else (words[-1].end if words else 0.0)


class Result:
    def __init__(self, segments, language="ja"):
        self.segments, self.language = segments, language


class Audio:
    def __init__(self, seconds):
        self.shape = (int(seconds * 16000),)

    def __getitem__(self, item):
        return self


class FakeModel:

    def __init__(self, mode="ok", transcript=None):
        self.mode, self.transcript, self.align_calls, self.transcribe_calls = mode, transcript or [], [], []
        self.device = "cpu"

    def align(self, audio, text, language=None, **kw):
        self.align_calls.append({"text": text, "language": language, **kw})
        cb = kw.get("progress_callback")
        if cb:
            for done in (10.0, 20.0, 30.0):
                cb(done, 30.0)
        if self.mode == "raise":
            raise RuntimeError("tokenizer exploded")
        if self.mode == "none":
            return None
        if self.mode == "warn":
            warnings.warn("Failed to align the last 3/10 words after 00:12.")
        lines = text.split("\n")
        if self.mode == "short":
            lines = lines[:-1]
        segs = []
        for n, line in enumerate(lines):
            t = n * 4.0
            if self.mode == "instant":
                words = [W(line, t, t, 0.1)]
            else:
                words = [W(line[: len(line) // 2], t, t + 1.5, 0.8), W(line[len(line) // 2:], t + 1.5, t + 3.0, 0.6)]
            segs.append(Seg(line, words))
        return Result(segs, language)

    def transcribe(self, audio, language=None, **kw):
        self.transcribe_calls.append({"language": language, **kw})
        if self.mode == "transcribe-raise":
            raise RuntimeError("no transcript")
        if kw.get("progress_callback"):
            kw["progress_callback"](5.0, 10.0)
        words = [W(t, s, e) for t, s, e in self.transcript]
        return Result([Seg(" ".join(w.word for w in words), words)] if words else [])


class FakeSW:
    __version__ = "9.9"

    def __init__(self, model=None, audio_seconds=30.0, audio_error=None, load_error=None):
        self.model, self.loads, self.audio_error, self.load_error = model or FakeModel(), [], audio_error, load_error
        outer = self

        class A:
            @staticmethod
            def load_audio(path, sr=None, verbose=None):
                if outer.audio_error:
                    raise outer.audio_error
                return Audio(audio_seconds)

        self.audio = A

    def load_model(self, name, **kw):
        self.loads.append((name, kw))
        if self.load_error:
            raise self.load_error
        return self.model


def engine(sw=None, **kw):
    return st.StableTsEngine(sw or FakeSW(**kw))


class Env(unittest.TestCase):
    def setUp(self):
        fd, self.audio = tempfile.mkstemp(suffix=".mp3")
        os.close(fd)
        self.addCleanup(os.unlink, self.audio)
        self.cancel = threading.Event()
        self.events = []
        self.ctx = EngineContext(lambda *a: self.events.append(a), self.cancel)

    def req(self, lines=JA, **options):
        return AlignRequest(self.audio, list(lines), language=options.pop("language", None), model=options.pop("model", "base"), options=options)


class FoldTest(unittest.TestCase):
    def test_fold(self):
        self.assertEqual(mt.fold("Ｈｅｌｌｏ,  World!"), "helloworld")
        self.assertEqual(mt.fold("カタカナ ひらがな"), "かたかなひらがな")
        self.assertEqual(mt.fold("「夜ニ紛レ」…"), "夜に紛れ")
        self.assertEqual(mt.fold(""), "")
        self.assertEqual(mt.fold(None), "")

    def test_guess_language(self):
        g = lambda *lines: mt.guess_language(lines)[0]
        self.assertEqual(g("千本桜 夜ニ紛レ"), "ja")
        self.assertEqual(g("한국어 가사입니다"), "ko")
        self.assertEqual(g("我爱你中国"), "zh")
        self.assertEqual(g("Привет, как дела"), "ru")
        self.assertIsNone(g("Hello darkness my old friend"))
        self.assertIsNone(g("123 ... !!!"))
        self.assertEqual(g("Hello こんにちは world"), "ja")
        self.assertIsNone(g("Hello 千本桜 world"))


class SegmentsTest(unittest.TestCase):
    def test_maps_segments_to_input_positions_and_skips_blank_lines(self):
        segs = [Seg("a", [W("a", 1.0, 2.0, 0.9), W("b", 2.0, 3.0, 0.5)]), Seg("b", [W("c", 4.0, 5.0)])]
        out = mt.segments_to_lines(segs, [0, 2], 4)
        self.assertEqual([(l.index, l.start, l.end, l.score) for l in out],
                         [(0, 1.0, 3.0, 0.7), (1, None, None, None), (2, 4.0, 5.0, None), (3, None, None, None)])

    def test_instant_words_stay_unplaced_and_zero_words_are_dropped(self):
        segs = [Seg("a", [W("a", 1.0, 1.0)]), Seg("b", [W("x", 2.0, 2.0), W("y", 2.0, 3.0)])]
        out = mt.segments_to_lines(segs, [0, 1], 2)
        self.assertEqual([(l.start, l.end) for l in out], [(None, None), (2.0, 3.0)])

    def test_segment_without_words_uses_its_own_times(self):
        out = mt.segments_to_lines([Seg("a", [], 1.0, 2.5)], [0], 1)
        self.assertEqual((out[0].start, out[0].end), (1.0, 2.5))

    def test_count_mismatch_is_refused(self):
        self.assertIsNone(mt.segments_to_lines([Seg("a", [W("a", 0, 1)])], [0, 1], 2))

    def test_placed_ratio(self):
        lines = [AlignedLine(0, 1.0, 2.0), AlignedLine(1, None), AlignedLine(2, 3.0, 3.0), AlignedLine(3, 4.0, None)]
        self.assertEqual(mt.placed_ratio(lines, 4), 0.5)
        self.assertEqual(mt.placed_ratio(lines, 0), 0.0)


class MatchLinesTest(unittest.TestCase):
    def words(self, text_by_time):
        return [(t, s, s + 1.0) for s, t in text_by_time]

    def test_exact_transcript_places_every_line(self):
        lines = ["hello world", "good night moon"]
        words = [("hello", 1.0, 2.0), ("world", 2.0, 3.0), ("good", 10.0, 11.0), ("night", 11.0, 12.0), ("moon", 12.0, 13.0)]
        out = mt.match_lines(lines, words)
        self.assertEqual((out[0].start, out[0].end), (1.0, 3.0))
        self.assertEqual((out[1].start, out[1].end), (10.0, 13.0))
        self.assertEqual(out[0].score, 1.0)

    def test_katakana_hiragana_and_noise_words_still_match(self):
        lines = ["ヨルニマギレ", "きみのこえも"]
        words = [("uh", 0.0, 1.0), ("よるに", 2.0, 3.0), ("まぎれ", 3.0, 4.0), ("la la", 5.0, 6.0), ("きみの", 8.0, 9.0), ("こえも", 9.0, 10.0)]
        out = mt.match_lines(lines, words)
        self.assertAlmostEqual(out[0].start, 2.0, places=1)
        self.assertAlmostEqual(out[1].end, 10.0, places=1)

    def test_a_line_that_is_not_sung_stays_unplaced_and_blank_lines_too(self):
        lines = ["alpha beta gamma", "", "completely different words", "delta epsilon"]
        words = [("alpha", 1, 2), ("beta", 2, 3), ("gamma", 3, 4), ("delta", 20, 21), ("epsilon", 21, 22)]
        out = mt.match_lines(lines, words)
        self.assertEqual([l.start is not None for l in out], [True, False, False, True])
        self.assertEqual([l.index for l in out], [0, 1, 2, 3])

    def test_times_never_go_backwards(self):
        lines = ["one two three", "four five six", "seven eight nine"]
        words = [("seven", 1, 2), ("eight", 2, 3), ("nine", 3, 4), ("one", 5, 6), ("two", 6, 7), ("three", 7, 8),
                 ("four", 9, 10), ("five", 10, 11), ("six", 11, 12)]
        placed = [l for l in mt.match_lines(lines, words) if l.start is not None]
        starts = [l.start for l in placed]
        self.assertEqual(starts, sorted(starts))

    def test_a_stray_match_far_away_does_not_stretch_a_line(self):
        lines = ["no kimi no koe"]
        words = [("no", 0.5, 1.0), ("filler", 2, 3)] + [("kimi", 100, 101), ("no", 101, 102), ("koe", 102, 103)]
        out = mt.match_lines(lines, words)
        self.assertGreaterEqual(out[0].start, 100.0)

    def test_empty_inputs(self):
        self.assertEqual([l.start for l in mt.match_lines(["a b"], [])], [None])
        self.assertEqual([l.start for l in mt.match_lines(["", " "], [("x", 0, 1)])], [None, None])


class EngineTest(Env):
    def test_primary_alignment_maps_lines_and_calls_stable_ts_as_documented(self):
        sw = FakeSW()
        res = st.StableTsEngine(sw).align(self.req(), self.ctx)
        self.assertEqual([l.start for l in res.lines], [0.0, 4.0, None, 8.0])
        self.assertAlmostEqual(res.lines[0].score, 0.7)
        self.assertEqual((res.engine, res.model, res.duration), ("stable-ts", "base", 30.0))
        call = sw.model.align_calls[0]
        self.assertEqual(call["text"], "千本桜 夜ニ紛レ\n君ノ声モ届カナイ\n萬世一系")
        self.assertEqual((call["language"], call["original_split"], call["verbose"]), ("ja", True, None))
        self.assertEqual(sw.model.transcribe_calls, [])
        self.assertTrue(any("language ja (kana" in n for n in res.notes))
        self.assertIn("aligning", [e[0] for e in self.events])

    def test_given_language_wins_and_latin_text_is_detected_from_the_audio(self):
        sw = FakeSW()
        st.StableTsEngine(sw).align(self.req(language="ko"), self.ctx)
        self.assertEqual(sw.model.align_calls[0]["language"], "ko")
        eng = st.StableTsEngine(sw)
        with mock.patch.object(eng, "_detect_language", return_value="fr"):
            res = eng.align(self.req(["Bonsoir la lune", "Bonne nuit"]), self.ctx)
        self.assertEqual(sw.model.align_calls[-1]["language"], "fr")
        self.assertTrue(any("detected from the audio" in n for n in res.notes))
        with mock.patch.object(eng, "_detect_language", return_value=None):
            res = eng.align(self.req(["Hello there", "General"]), self.ctx)
        self.assertEqual(sw.model.align_calls[-1]["language"], "en")
        self.assertTrue(any("English assumed" in n for n in res.notes))

    def test_poor_alignment_uses_transcribe_and_match(self):
        transcript = [("千本桜", 1.0, 2.0), ("夜に", 2.0, 3.0), ("紛れ", 3.0, 4.0), ("君の", 6.0, 7.0), ("声も", 7.0, 8.0), ("届かない", 8.0, 9.5),
                      ("萬世", 12.0, 13.0), ("一系", 13.0, 14.0)]
        sw = FakeSW(FakeModel("instant", transcript))
        res = st.StableTsEngine(sw).align(self.req(), self.ctx)
        self.assertEqual(res.engine, "stable-ts+fallback")
        self.assertEqual([l.start is not None for l in res.lines], [True, True, False, True])
        self.assertAlmostEqual(res.lines[3].start, 12.0, places=1)
        self.assertEqual(sw.model.transcribe_calls[0]["language"], "ja")
        self.assertTrue(sw.model.transcribe_calls[0]["word_timestamps"])
        self.assertTrue(any("used instead" in n for n in res.notes))

    def test_a_failing_primary_and_a_segment_mismatch_both_fall_back(self):
        transcript = [("千本桜", 1.0, 2.0), ("夜に紛れ", 2.0, 4.0)]
        for mode in ("raise", "none", "short"):
            res = st.StableTsEngine(FakeSW(FakeModel(mode, transcript))).align(self.req(), self.ctx)
            self.assertEqual(res.engine, "stable-ts+fallback", mode)
            self.assertTrue(any("alignment failed" in n for n in res.notes), mode)

    def test_fallback_that_is_not_better_is_not_used(self):
        sw = FakeSW(FakeModel("ok", [("千本桜", 1.0, 2.0)]))
        res = st.StableTsEngine(sw).align(self.req(min_quality=1.5), self.ctx)
        self.assertEqual(res.engine, "stable-ts")
        self.assertTrue(any("not better" in n for n in res.notes))

    def test_nothing_placed_is_an_error_with_the_notes_as_detail(self):
        with self.assertRaises(EngineError) as cm:
            st.StableTsEngine(FakeSW(FakeModel("raise", []))).align(self.req(), self.ctx)
        self.assertEqual(cm.exception.kind, "alignment_failed")
        self.assertIn("tokenizer exploded", cm.exception.detail)

    def test_no_fallback_option(self):
        sw = FakeSW(FakeModel("instant", [("千本桜", 1.0, 2.0)]))
        with self.assertRaises(EngineError):
            st.StableTsEngine(sw).align(self.req(no_fallback=True), self.ctx)
        self.assertEqual(sw.model.transcribe_calls, [])

    def test_a_failing_transcription_is_a_note_not_a_crash(self):
        sw = FakeSW(FakeModel("transcribe-raise"))
        sw.model.align = lambda *a, **k: Result([Seg("x", [W("x", 1, 1)]) for _ in range(3)])
        with self.assertRaises(EngineError) as cm:
            st.StableTsEngine(sw).align(self.req(), self.ctx)
        self.assertIn("transcription failed", cm.exception.detail)

    def test_stable_ts_warnings_become_notes(self):
        res = st.StableTsEngine(FakeSW(FakeModel("warn"))).align(self.req(), self.ctx)
        self.assertTrue(any("Failed to align the last 3/10 words" in n for n in res.notes))

    def test_model_is_loaded_once_and_reloaded_when_it_changes(self):
        sw = FakeSW()
        eng = st.StableTsEngine(sw)
        folder = os.path.join(tempfile.mkdtemp(), "models")
        eng.align(self.req(model_dir=folder, device="cpu"), self.ctx)
        eng.align(self.req(model_dir=folder, device="cpu"), self.ctx)
        self.assertEqual(len(sw.loads), 1)
        self.assertEqual(sw.loads[0], ("base", {"device": "cpu", "download_root": folder}))
        self.assertTrue(os.path.isdir(folder))
        eng.align(self.req(model="small", model_dir=folder, device="cpu"), self.ctx)
        self.assertEqual([l[0] for l in sw.loads], ["base", "small"])

    def test_load_failures_are_named(self):
        with self.assertRaises(EngineError) as cm:
            st.StableTsEngine(FakeSW(load_error=RuntimeError("urlopen error [Errno -2] Name or service not known"))).align(self.req(), self.ctx)
        self.assertEqual(cm.exception.kind, "model_unavailable")
        self.assertIn("internet connection", cm.exception.message)
        with self.assertRaises(EngineError) as cm:
            st.StableTsEngine(FakeSW(load_error=RuntimeError("CUDA out of memory. Tried to allocate 2 GiB"))).align(self.req(model="large"), self.ctx)
        self.assertEqual(cm.exception.kind, "memory")

    def test_audio_problems(self):
        with self.assertRaises(EngineError) as cm:
            st.StableTsEngine(FakeSW()).align(AlignRequest("/no/such.mp3", ["x"]), self.ctx)
        self.assertEqual(cm.exception.kind, "bad_input")
        with self.assertRaises(EngineError) as cm:
            st.StableTsEngine(FakeSW(audio_error=RuntimeError("Failed to load audio: ffmpeg not found"))).align(self.req(), self.ctx)
        self.assertEqual(cm.exception.kind, "bad_audio")
        self.assertIn("ffmpeg must be installed", cm.exception.message)
        with self.assertRaises(EngineError) as cm:
            st.StableTsEngine(FakeSW(audio_seconds=0.2)).align(self.req(), self.ctx)
        self.assertIn("only 0.2 s", cm.exception.message)

    def test_missing_audio_is_reported_without_importing_torch(self):
        eng = st.StableTsEngine()
        with mock.patch.object(st, "_import", side_effect=AssertionError("must not import")):
            with self.assertRaises(EngineError) as cm:
                eng.align(AlignRequest("/no/such.mp3", ["x"]), self.ctx)
        self.assertEqual(cm.exception.kind, "bad_input")

    def test_cancel_inside_the_progress_callback_stops_stable_ts(self):
        sw = FakeSW()
        orig = sw.model.align

        def align(audio, text, language=None, **kw):
            self.cancel.set()
            return orig(audio, text, language, **kw)

        sw.model.align = align
        with self.assertRaises(Cancelled):
            st.StableTsEngine(sw).align(self.req(), self.ctx)

    def test_not_installed(self):
        eng = st.StableTsEngine()
        with mock.patch.object(st, "_import", side_effect=ImportError("No module named 'stable_whisper'")):
            with self.assertRaises(EngineError) as cm:
                eng.align(self.req(), self.ctx)
            info = eng.probe()
        self.assertEqual(cm.exception.kind, "unavailable")
        self.assertIn("pip install stable-ts", cm.exception.message)
        self.assertEqual((info["available"], "pip install stable-ts" in info["reason"]), (False, True))

    def test_broken_torch_install_is_unavailable_too(self):
        with mock.patch.object(st, "_import", side_effect=OSError("DLL load failed while importing _C")):
            info = st.StableTsEngine().probe()
        self.assertFalse(info["available"])
        self.assertIn("DLL load failed", info["reason"])

    def test_probe_reports_versions_and_gpu(self):
        torch = mock.Mock(__version__="2.5.0")
        torch.cuda.is_available.return_value = True
        torch.cuda.get_device_name.return_value = "RTX 4070"
        mods = {"torch": torch, "whisper": mock.Mock(__version__="20240930")}
        with mock.patch.object(st, "_import", lambda name: mods[name]):
            info = st.StableTsEngine(FakeSW()).probe()
        self.assertEqual((info["available"], info["stable_ts"], info["torch"], info["cuda"], info["gpu"], info["whisper"]),
                         (True, "9.9", "2.5.0", True, "RTX 4070", "20240930"))

    def test_device_choice(self):
        torch = mock.Mock()
        torch.cuda.is_available.return_value = False
        with mock.patch.object(st, "_import", lambda name: torch):
            self.assertEqual(st.StableTsEngine._device(None), "cpu")
            torch.cuda.is_available.return_value = True
            self.assertEqual(st.StableTsEngine._device("auto"), "cuda")
            self.assertEqual(st.StableTsEngine._device("cpu"), "cpu")


class ProbeAndClientTest(TempHome):
    def test_probe_through_a_real_worker(self):
        with SyncWorker() as w:
            self.assertEqual(w.probe("selftest"), {"engine": "selftest", "available": True})
            info = w.probe("stable-ts", timeout=120)
            self.assertIn("available", info)
            with self.assertRaises(SyncError) as cm:
                w.probe("nope")
            self.assertEqual(cm.exception.kind, "unknown_engine")
            self.assertTrue(w.alive)

    def test_ffmpeg_folder_goes_first_on_the_workers_path(self):
        code = ("import sys, os, json; sys.stdout.write(json.dumps({'event': 'ready', 'protocol': 1, 'path': os.environ['PATH']}) + '\\n');"
                "sys.stdout.flush(); import time; time.sleep(5)")
        folder = tempfile.mkdtemp()
        for given in (folder, os.path.join(folder, "ffmpeg.exe")):
            w = SyncWorker(command=[sys.executable, "-c", code], ffmpeg_location=given)
            try:
                self.assertTrue(w.start()["path"].startswith(folder + os.pathsep))
            finally:
                w._end()

    def run_cli(self, *argv):
        import contextlib

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_lyric_file_parsing_drops_time_tags_and_headers(self):
        from app.cli.main import _lyric_lines

        text = "\ufeff[ar:Kurousa-P]\n[ti:千本桜]\n[00:12.34] 千本桜 夜ニ紛レ\n01:05.5  second\r\n\nplain line\n\n\n"
        self.assertEqual(_lyric_lines(text), ["千本桜 夜ニ紛レ", "second", "", "plain line"])
        self.assertEqual(_lyric_lines("12:00 noon song\n(00:03) in brackets"), ["noon song", "in brackets"])
        self.assertEqual(_lyric_lines("My 2:00 am blues"), ["My 2:00 am blues"])

    def test_probe_command(self):
        code, out, _ = self.run_cli("sync", "probe", "--engine", "selftest")
        self.assertEqual(code, 0)
        self.assertIn("available: yes", out)
        self.assertIn("models folder", out)
        code, out, _ = self.run_cli("sync", "probe")
        self.assertIn("engine: stable-ts", out)
        self.assertEqual(code, 0 if "available: yes" in out else 1)


if __name__ == "__main__":
    unittest.main()
