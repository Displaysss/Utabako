import io
import json
import os
import subprocess
import sys
import threading
import time
import unittest
import unittest.mock

from app.cli.main import main
from app.core.download.ytdlp import DownloadCancelled, DownloadError
from app.core.sync import engines, selftest
from app.core.sync import worker as wk
from app.core.sync.client import SyncError, SyncWorker, run_alignment, worker_command
from app.core.sync.protocol import PROTOCOL_VERSION, AlignedLine, AlignRequest, AlignResult, decode, encode
from tests.helpers import TempHome

LINES = ["千本桜", 'a "quoted" \\ line\t🎵', "", "third"]


def req(lines=LINES, **options):
    return AlignRequest("x.mp3", list(lines), language="ja", options=options)


class ProtocolTest(unittest.TestCase):
    def test_lines_are_ascii_only_and_round_trip(self):
        msg = {"event": "x", "text": "千本桜 🎵 \"q\" \\ \n"}
        raw = encode(msg)
        raw.decode("ascii")
        self.assertEqual(raw.count(b"\n"), 1)
        self.assertEqual(decode(raw), msg)

    def test_decode_ignores_noise(self):
        for junk in (b"", b"\n", b"hello\n", b"{broken\n", b"[1, 2]\n", b"123\n", "ありがとう"):
            self.assertIsNone(decode(junk))

    def test_request_validation(self):
        ok = AlignRequest.from_dict({"audio": "a.mp3", "lines": ["x"], "language": "ja", "model": "small", "options": {"k": 1}})
        self.assertEqual((ok.audio, ok.language, ok.model, ok.options), ("a.mp3", "ja", "small", {"k": 1}))
        self.assertEqual(AlignRequest.from_dict({"audio": "a", "lines": ["x"]}).model, "base")
        for bad, word in (([], "object"), ({"lines": ["x"]}, "audio"), ({"audio": "a", "lines": "x"}, "list of strings"),
                          ({"audio": "a", "lines": [1]}, "list of strings"), ({"audio": "a", "lines": ["", "  "]}, "no text"),
                          ({"audio": "a", "lines": ["x"], "options": 5}, "options"), ({"audio": "a", "lines": ["x"] * 6000}, "too many")):
            with self.assertRaisesRegex(ValueError, word):
                AlignRequest.from_dict(bad)

    def test_result_round_trip_and_checks(self):
        r = AlignResult([AlignedLine(0, 1.0, 2.0, 0.9), AlignedLine(1, None), AlignedLine(2, 3.0)], 0.8, "e", "base", 10.0, 1.5, 20.0, ["n"])
        back = AlignResult.from_dict(json.loads(json.dumps(r.to_dict())))
        self.assertEqual(back, r)
        self.assertEqual((back.placed, back.monotonic), (2, True))
        self.assertFalse(AlignResult([AlignedLine(0, 5.0), AlignedLine(1, 2.0)]).monotonic)


class EngineTest(unittest.TestCase):
    def ctx(self):
        cancel = threading.Event()
        return engines.EngineContext(lambda *a: None, cancel), cancel

    def test_selftest_spreads_lines_and_skips_blanks(self):
        ctx, _ = self.ctx()
        res = engines.get_engine("selftest").align(req(duration=30), ctx)
        starts = [l.start for l in res.lines]
        self.assertEqual(starts, [0.0, 10.0, None, 20.0])
        self.assertIn(f"sha1:{engines.text_digest(LINES)}", res.notes)

    def test_cancel_stops_a_slow_engine(self):
        ctx, cancel = self.ctx()
        threading.Timer(0.1, cancel.set).start()
        began = time.monotonic()
        with self.assertRaises(engines.Cancelled):
            engines.get_engine("selftest").align(req(mode="slow", seconds=20), ctx)
        self.assertLess(time.monotonic() - began, 1.5)

    def test_engine_lookup(self):
        self.assertEqual(engines.get_engine("stable-ts").name, "stable-ts")
        self.assertNotIn("torch", sys.modules)
        with self.assertRaises(engines.EngineError) as cm:
            engines.get_engine("nope")
        self.assertEqual(cm.exception.kind, "unknown_engine")


class WorkerInProcessTest(unittest.TestCase):

    def run_worker(self, commands: list[dict], factory=engines.get_engine):
        r, w = os.pipe()
        source, feed = os.fdopen(r, "rb"), os.fdopen(w, "wb", buffering=0)
        out = io.BytesIO()
        worker = wk.Worker(source, out, factory)
        thread = threading.Thread(target=worker.serve, daemon=True)
        thread.start()
        for c in commands:
            feed.write(encode(c))
        ends = lambda: [e for e in map(decode, out.getvalue().splitlines()) if e and e["event"] in ("result", "cancelled", "error")]
        deadline = time.monotonic() + 10
        while len(ends()) < len(commands) and time.monotonic() < deadline:
            time.sleep(0.02)
        feed.write(encode({"cmd": "shutdown"}))
        thread.join(5)
        feed.close()
        source.close()
        self.assertFalse(thread.is_alive())
        return [decode(x) for x in out.getvalue().splitlines()]

    def test_ready_first_then_one_end_event_per_request(self):
        evs = self.run_worker([{"cmd": "align", "id": 7, "engine": "selftest", "request": req().to_dict()}])
        self.assertEqual(evs[0]["event"], "ready")
        self.assertEqual(evs[0]["protocol"], PROTOCOL_VERSION)
        ends = [e for e in evs if e["event"] in ("result", "cancelled", "error")]
        self.assertEqual([(e["event"], e["id"]) for e in ends], [("result", 7)])

    def test_bad_request_and_unknown_engine_are_reported(self):
        evs = self.run_worker([{"cmd": "align", "id": 1, "engine": "selftest", "request": {"audio": ""}},
                               {"cmd": "align", "id": 2, "engine": "nope", "request": req().to_dict()}])
        errors = {e["id"]: e["kind"] for e in evs if e["event"] == "error"}
        self.assertEqual(errors, {1: "bad_input", 2: "unknown_engine"})

    def test_an_exception_in_an_engine_still_ends_the_request(self):
        class Bad:
            def align(self, r, c):
                raise ZeroDivisionError("boom")

        evs = self.run_worker([{"cmd": "align", "id": 1, "engine": "x", "request": req().to_dict()}], lambda name: Bad())
        err = [e for e in evs if e["event"] == "error"][0]
        self.assertEqual((err["kind"], err["message"]), ("engine", "ZeroDivisionError: boom"))
        self.assertIn("Traceback", err["detail"])

    def test_peak_memory_is_a_number_or_none(self):
        v = wk.peak_rss_mb()
        self.assertTrue(v is None or v > 1)


class ClientTest(unittest.TestCase):

    def setUp(self):
        self.w = SyncWorker(kill_grace=1.0)
        self.addCleanup(self.w.close)

    def align(self, request=None, **kw):
        return self.w.align(request or req(), engine="selftest", **kw)

    def test_align_progress_and_text_intact(self):
        seen = []
        res = self.align(on_progress=lambda s, p, m: seen.append((s, p)), timeout=15)
        self.assertEqual((res.placed, res.engine), (3, "selftest"))
        self.assertTrue(any(s == "aligning" for s, _ in seen))
        self.assertIn(f"sha1:{engines.text_digest(LINES)}", res.notes)
        self.assertNotEqual(self.w.pid, os.getpid())
        self.assertTrue(res.peak_rss_mb is None or res.peak_rss_mb < 200)

    def test_one_worker_serves_many_requests(self):
        self.align()
        pid = self.w.pid
        self.align()
        self.assertEqual(self.w.pid, pid)

    def test_noise_does_not_break_the_protocol(self):
        self.assertEqual(self.align(req(mode="noise")).placed, 3)

    def test_soft_cancel_keeps_the_worker(self):
        ev = threading.Event()
        threading.Timer(0.2, ev.set).start()
        began = time.monotonic()
        with self.assertRaises(DownloadCancelled):
            self.align(req(mode="slow", seconds=30), cancel=ev, timeout=20)
        self.assertLess(time.monotonic() - began, 2.0)
        self.assertTrue(self.w.alive)
        self.assertEqual(self.align().placed, 3)

    def test_hard_cancel_ends_a_hung_engine_and_the_next_call_restarts(self):
        ev = threading.Event()
        self.align()
        first = self.w.pid
        threading.Timer(0.2, ev.set).start()
        with self.assertRaises(DownloadCancelled):
            self.align(req(mode="hang"), cancel=ev, timeout=20)
        self.assertFalse(self.w.alive)
        self.assertTrue(self.w.killed)
        self.assertEqual(self.align().placed, 3)
        self.assertNotEqual(self.w.pid, first)

    def test_already_cancelled_event_cancels_at_once(self):
        ev = threading.Event()
        ev.set()
        with self.assertRaises(DownloadCancelled):
            self.align(req(mode="slow", seconds=30), cancel=ev, timeout=20)

    def test_timeout_ends_the_process(self):
        with self.assertRaises(SyncError) as cm:
            self.align(req(mode="slow", seconds=30), timeout=0.6)
        self.assertEqual((cm.exception.kind, cm.exception.retryable), ("timeout", False))
        self.assertFalse(self.w.alive)

    def test_crash_report_has_exit_code_and_stderr(self):
        with self.assertRaises(SyncError) as cm:
            self.align(req(mode="crash"))
        e = cm.exception
        self.assertEqual(e.kind, "crashed")
        self.assertIn("13", e.message)
        self.assertIn("crash on purpose", e.detail)
        self.assertEqual(self.align().placed, 3)

    def test_engine_errors_keep_kind_message_and_detail(self):
        for mode, kind in (("error", "engine"), ("memory", "memory")):
            with self.assertRaises(SyncError) as cm:
                self.align(req(mode=mode))
            self.assertEqual(cm.exception.kind, kind)
        with self.assertRaises(SyncError) as cm:
            self.align(req(mode="error"))
        self.assertIn("detail line 2", cm.exception.detail)

    def test_errors_are_download_errors_for_the_queue(self):
        with self.assertRaises(DownloadError) as cm:
            self.w.align(req(), engine="stable-ts")
        self.assertEqual(cm.exception.kind, "bad_input")
        self.assertFalse(cm.exception.retryable)

    def test_bad_input_comes_back_from_the_worker(self):
        with self.assertRaises(SyncError) as cm:
            self.align(AlignRequest("x.mp3", [" "]))
        self.assertEqual(cm.exception.kind, "bad_input")

    def test_close_ends_the_process(self):
        self.w.start()
        proc = self.w._proc
        self.w.close()
        self.assertIsNotNone(proc.poll())
        self.assertFalse(self.w.alive)

    def test_start_failures(self):
        with self.assertRaises(SyncError) as cm:
            SyncWorker(command=["/no/such/program"]).start()
        self.assertEqual(cm.exception.kind, "worker_start")
        with self.assertRaises(SyncError) as cm:
            SyncWorker(command=[sys.executable, "-c", "import sys; sys.exit(3)"]).start()
        self.assertEqual(cm.exception.kind, "worker_start")
        self.assertIn("exit code 3", cm.exception.message)
        with self.assertRaises(SyncError) as cm:
            SyncWorker(command=[sys.executable, "-c", "import time; time.sleep(30)"], start_timeout=0.5).start()
        self.assertIn("did not start", cm.exception.message)

    def test_wrong_protocol_version_is_refused(self):
        code = "import sys; sys.stdout.write('{\"event\":\"ready\",\"protocol\":99}\\n'); sys.stdout.flush(); import time; time.sleep(5)"
        with self.assertRaises(SyncError) as cm:
            SyncWorker(command=[sys.executable, "-c", code]).start()
        self.assertEqual(cm.exception.kind, "protocol")

    def test_run_alignment_ends_its_worker(self):
        res = run_alignment(req(), engine="selftest", timeout=15)
        self.assertEqual(res.placed, 3)

    def test_worker_exits_when_the_app_disappears(self):
        proc = subprocess.Popen(worker_command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=SyncWorker().cwd)
        self.assertEqual(decode(proc.stdout.readline())["event"], "ready")
        proc.stdin.write(encode({"cmd": "align", "id": 1, "engine": "selftest", "request": req(mode="hang").to_dict()}))
        proc.stdin.flush()
        time.sleep(0.3)
        proc.stdin.close()
        self.assertEqual(proc.wait(timeout=wk.ORPHAN_EXIT_SECONDS + 5), 2)
        proc.stdout.close()
        proc.stderr.close()


class SelfTestTest(unittest.TestCase):
    def test_all_checks_pass(self):
        checks = selftest.run_selftest()
        self.assertTrue(all(c.ok for c in checks), [(c.name, c.detail) for c in checks if not c.ok])
        self.assertEqual(len(checks), 12)


class SyncCliTest(TempHome):
    def run_cli(self, *argv):
        import contextlib

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def lyrics(self):
        path = os.path.join(self.home, "l.txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("千本桜\n\nsecond line\n")
        return path

    def test_selftest_command(self):
        code, out, _ = self.run_cli("sync", "selftest", "--json", os.path.join(self.home, "c.json"))
        self.assertEqual(code, 0, out)
        self.assertIn("12 of 12 checks passed", out)
        with open(os.path.join(self.home, "c.json"), encoding="utf-8") as fh:
            self.assertEqual(len(json.load(fh)), 12)

    def test_align_with_the_selftest_engine(self):
        code, out, err = self.run_cli("sync", "align", "--lyrics", self.lyrics(), "--engine", "selftest", "--option", "duration=20")
        self.assertEqual(code, 0, err)
        self.assertIn("00:00.00  千本桜", out)
        self.assertIn("00:10.00  second line", out)
        self.assertIn("2 of 2 lines placed", err)

    def test_align_errors(self):
        code, _, err = self.run_cli("sync", "align", "song.mp3", "--lyrics", self.lyrics())
        self.assertEqual(code, 1)
        self.assertIn("[bad_input]", err)
        self.assertEqual(self.run_cli("sync", "align", "--lyrics", self.lyrics())[0], 2)
        code, _, err = self.run_cli("sync", "align", "--lyrics", self.lyrics(), "--engine", "selftest", "--option", "mode=slow", "--option", "seconds=30", "--timeout", "0.5")
        self.assertEqual((code, "[timeout]" in err), (1, True))
        self.assertEqual(self.run_cli("sync", "align", "--lyrics", "/no/file.txt")[0], 1)


if __name__ == "__main__":
    unittest.main()
