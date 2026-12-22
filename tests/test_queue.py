import contextlib
import http.server
import io
import json
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from app.cli.main import main
from app.core import settings as settings_mod
from app.core.cache import Cache
from app.core.download import queue as qm
from app.core.download import ytdlp as yd
from app.core.events import ErrorEvent, EventBus, JobProgress, JobStateChanged
from app.core.models import Job, JobState, TrackMeta
from tests.helpers import TempHome
from tests.test_download import HAS_FFMPEG, HAS_YTDLP, VID, _Handler, good_script, make_factory

S = JobState


def wait_for(predicate, timeout=5.0, step=0.01):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(step)
    return predicate()


class QueueBase(unittest.TestCase):
    def setUp(self):
        self.db = Cache(":memory:")
        self.bus = EventBus()
        self.events = []
        self.bus.subscribe(self.events.append)
        self.queues = []

    def tearDown(self):
        for q in self.queues:
            q.stop(timeout=3)
        self.db.close()

    def make(self, runner, **kw):
        kw.setdefault("poll", 0.02)
        kw.setdefault("retry_base", 0.01)
        q = qm.JobQueue(self.db, runner, bus=self.bus, **kw)
        self.queues.append(q)
        return q

    def states_of(self, job_id):
        return [(e.old, e.new) for e in self.events if isinstance(e, JobStateChanged) and e.job_id == job_id]


class StorageTest(QueueBase):
    def test_add_and_read_back(self):
        q = self.make(lambda j, c: {})
        job, created = q.add("  dQw4w9WgXcQ ", {"format": "m4a", "name": "A - B"})
        self.assertTrue(created)
        self.assertEqual((job.state, job.input, job.attempts), (S.QUEUED, "dQw4w9WgXcQ", 0))
        self.assertEqual(job.options, {"format": "m4a", "name": "A - B"})
        self.assertGreater(job.created_at, 0)
        self.assertEqual(q.get(job.id).input, "dQw4w9WgXcQ")
        self.assertIsNone(q.get(999))
        self.assertEqual(self.states_of(job.id), [("", "queued")])

    def test_empty_input_is_refused(self):
        q = self.make(lambda j, c: {})
        with self.assertRaises(ValueError):
            q.add("   ")

    def test_same_video_in_any_form_is_not_added_twice(self):
        q = self.make(lambda j, c: {})
        a, _ = q.add("dQw4w9WgXcQ")
        b, created = q.add("https://music.youtube.com/watch?v=dQw4w9WgXcQ&list=RDAMVMdQw4w9WgXcQ")
        self.assertFalse(created)
        self.assertEqual(a.id, b.id)
        c, created = q.add("dQw4w9WgXcQ", dedupe=False)
        self.assertTrue(created)
        self.assertNotEqual(a.id, c.id)

    def test_finished_job_does_not_block_a_new_one(self):
        q = self.make(lambda j, c: {})
        a, _ = q.add("dQw4w9WgXcQ")
        q.cancel(a.id)
        b, created = q.add("dQw4w9WgXcQ")
        self.assertTrue(created)

    def test_text_inputs_compare_case_and_spacing_insensitively(self):
        q = self.make(lambda j, c: {})
        q.add("Kurousa-P  Senbonzakura")
        _, created = q.add("kurousa-p senbonzakura")
        self.assertFalse(created)

    def test_list_filters_and_counts(self):
        q = self.make(lambda j, c: {})
        ids = [q.add(f"aaaaaaaaaa{i}")[0].id for i in range(3)]
        q.cancel(ids[1])
        self.assertEqual([j.id for j in q.list()], ids)
        self.assertEqual([j.id for j in q.list([S.CANCELLED])], [ids[1]])
        self.assertEqual([j.id for j in q.list(newest_first=True, limit=1)], [ids[2]])
        self.assertEqual(q.list([]), [])
        c = q.counts()
        self.assertEqual((c["queued"], c["cancelled"], c["done"]), (2, 1, 0))

    def test_old_database_gets_the_new_columns(self):
        tmp = tempfile.mkdtemp()
        path = Path(tmp) / "old.db"
        con = sqlite3.connect(path)
        con.executescript("""
            CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, state TEXT NOT NULL, input TEXT NOT NULL,
              meta_json TEXT, error TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL);
            INSERT INTO jobs (state, input, created_at, updated_at) VALUES ('queued', 'dQw4w9WgXcQ', 1, 1);
            PRAGMA user_version=1;""")
        con.commit()
        con.close()
        with Cache(path) as db:
            q = qm.JobQueue(db, lambda j, c: {})
            job = q.list()[0]
            self.assertEqual((job.input, job.attempts, job.options), ("dQw4w9WgXcQ", 0, {}))
            q.add("aaaaaaaaaaa", {"x": 1})
            self.assertEqual(q.list()[1].options, {"x": 1})
        with Cache(path) as db:
            self.assertEqual(len(qm.JobQueue(db, lambda j, c: {}).list()), 2)

    def test_unknown_state_in_the_file_reads_as_failed(self):
        q = self.make(lambda j, c: {})
        job, _ = q.add("dQw4w9WgXcQ")
        self.db.execute("UPDATE jobs SET state='from_the_future' WHERE id=?", (job.id,))
        self.assertEqual(q.get(job.id).state, S.FAILED)

    def test_retry_delay_grows_and_is_capped(self):
        self.assertEqual([qm.retry_delay(30, n) for n in (1, 2, 3, 4)], [30, 120, 480, 1800])
        self.assertEqual(qm.retry_delay(30, 9), 1800)


class RunTest(QueueBase):
    def test_job_runs_to_done_with_events(self):
        def runner(job, ctx):
            ctx.report("downloading", 50.0, "half", speed=1000.0)
            return {"path": "x.mp3"}

        q = self.make(runner)
        job, _ = q.add("dQw4w9WgXcQ")
        q.start()
        self.assertTrue(q.wait_idle(5))
        self.assertTrue(wait_for(lambda: q.get(job.id).state == S.DONE))
        done = q.get(job.id)
        self.assertEqual((done.result, done.attempts, done.error), ({"path": "x.mp3"}, 1, None))
        self.assertEqual(self.states_of(job.id), [("", "queued"), ("queued", "downloading"), ("downloading", "done")])
        prog = [e for e in self.events if isinstance(e, JobProgress)]
        self.assertEqual((prog[0].stage, prog[0].percent, prog[0].message), ("downloading", 50.0, "half"))
        self.assertIsNone(q.live(job.id))

    def test_live_progress_of_a_running_job(self):
        go, seen = threading.Event(), threading.Event()

        def runner(job, ctx):
            ctx.report("downloading", 40.0, "", speed=2048.0, eta=3)
            seen.set()
            go.wait(5)
            return {}

        q = self.make(runner)
        job, _ = q.add("dQw4w9WgXcQ")
        q.start()
        self.assertTrue(seen.wait(5))
        live = q.live(job.id)
        self.assertEqual((live["stage"], live["percent"], live["speed"], live["eta"]), ("downloading", 40.0, 2048.0, 3))
        go.set()
        self.assertTrue(q.wait_idle(5))

    def test_runs_in_order_with_one_at_a_time(self):
        order, running, peak = [], [0], [0]
        lock = threading.Lock()

        def runner(job, ctx):
            with lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
                order.append(job.input)
            time.sleep(0.02)
            with lock:
                running[0] -= 1
            return {}

        q = self.make(runner, max_concurrent=1)
        for i in range(4):
            q.add(f"aaaaaaaaaa{i}")
        q.start()
        self.assertTrue(q.wait_idle(5))
        self.assertEqual(order, [f"aaaaaaaaaa{i}" for i in range(4)])
        self.assertEqual(peak[0], 1)

    def test_concurrency_limit_is_respected_and_used(self):
        running, peak = [0], [0]
        lock = threading.Lock()

        def runner(job, ctx):
            with lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
            time.sleep(0.05)
            with lock:
                running[0] -= 1
            return {}

        q = self.make(runner, max_concurrent=2)
        for i in range(6):
            q.add(f"aaaaaaaaaa{i}")
        q.start()
        self.assertTrue(q.wait_idle(10))
        self.assertEqual(peak[0], 2)
        self.assertEqual(q.counts()["done"], 6)

    def test_limit_is_clamped_and_can_change(self):
        q = self.make(lambda j, c: {}, max_concurrent=99)
        self.assertEqual(q.max_concurrent, qm.MAX_CONCURRENT_LIMIT)
        q.set_max_concurrent(0)
        self.assertEqual(q.max_concurrent, 1)

    def test_raising_the_limit_while_running_starts_more(self):
        gate = threading.Event()
        started = []

        def runner(job, ctx):
            started.append(job.id)
            gate.wait(5)
            return {}

        q = self.make(runner, max_concurrent=1)
        for i in range(3):
            q.add(f"aaaaaaaaaa{i}")
        q.start()
        self.assertTrue(wait_for(lambda: len(started) == 1))
        time.sleep(0.1)
        self.assertEqual(len(started), 1)
        q.set_max_concurrent(3)
        self.assertTrue(wait_for(lambda: len(started) == 3))
        gate.set()
        self.assertTrue(q.wait_idle(5))

    def test_job_added_while_running_is_picked_up(self):
        q = self.make(lambda j, c: {})
        q.start()
        job, _ = q.add("dQw4w9WgXcQ")
        self.assertTrue(wait_for(lambda: q.get(job.id).state == S.DONE))

    def test_job_added_by_another_connection_is_picked_up_by_polling(self):
        q = self.make(lambda j, c: {})
        q.start()
        time.sleep(0.05)
        self.db.execute("INSERT INTO jobs (state, input, created_at, updated_at) VALUES ('queued', 'dQw4w9WgXcQ', 1, 1)")
        self.assertTrue(wait_for(lambda: q.counts()["done"] == 1))

    def test_pause_and_resume(self):
        q = self.make(lambda j, c: {})
        q.pause()
        job, _ = q.add("dQw4w9WgXcQ")
        q.start()
        time.sleep(0.15)
        self.assertEqual(q.get(job.id).state, S.QUEUED)
        self.assertFalse(q.wait_idle(0.2))
        q.resume()
        self.assertTrue(q.wait_idle(5))
        self.assertEqual(q.get(job.id).state, S.DONE)

    def test_runner_can_walk_the_job_through_later_states_and_save_meta(self):
        def runner(job, ctx):
            ctx.set_state(S.TAGGING)
            ctx.set_meta(TrackMeta(title="千本桜", artists=["黒うさP"], video_id=VID))
            ctx.set_state(S.LYRICS)
            with self.assertRaises(ValueError):
                ctx.set_state(S.DONE)
            return {}

        q = self.make(runner)
        job, _ = q.add(VID)
        q.start()
        self.assertTrue(q.wait_idle(5))
        self.assertTrue(wait_for(lambda: q.get(job.id).state == S.DONE))
        got = q.get(job.id)
        self.assertEqual((got.meta.title, got.meta.artists), ("千本桜", ["黒うさP"]))
        self.assertEqual([n for _, n in self.states_of(job.id)], ["queued", "downloading", "tagging", "lyrics", "done"])


class RetryTest(QueueBase):
    def test_retryable_error_is_tried_again_until_it_works(self):
        calls = []

        def runner(job, ctx):
            calls.append(1)
            if len(calls) < 3:
                raise yd.DownloadError("network", "no connection", "boom")
            return {"path": "ok.mp3"}

        q = self.make(runner, max_attempts=3)
        job, _ = q.add(VID)
        q.start()
        self.assertTrue(q.wait_idle(5))
        self.assertTrue(wait_for(lambda: q.get(job.id).state == S.DONE))
        got = q.get(job.id)
        self.assertEqual((got.attempts, got.result, got.error, got.error_kind), (3, {"path": "ok.mp3"}, None, None))
        self.assertEqual(self.states_of(job.id).count(("downloading", "queued")), 2)
        waiting = [e for e in self.events if isinstance(e, JobProgress) and e.stage == "waiting"]
        self.assertEqual(len(waiting), 2)
        self.assertIn("try 1 of 3", waiting[0].message)

    def test_gives_up_after_max_attempts(self):
        q = self.make(lambda j, c: (_ for _ in ()).throw(yd.DownloadError("rate_limit", "slow down", "HTTP 429")), max_attempts=2)
        job, _ = q.add(VID)
        q.start()
        self.assertTrue(q.wait_idle(5))
        self.assertTrue(wait_for(lambda: q.get(job.id).state == S.FAILED))
        got = q.get(job.id)
        self.assertEqual((got.attempts, got.error_kind, got.error), (2, "rate_limit", "slow down"))
        self.assertEqual((got.result["detail"], got.result["retryable"], got.result["attempts"]), ("HTTP 429", True, 2))
        errors = [e for e in self.events if isinstance(e, ErrorEvent)]
        self.assertEqual((len(errors), errors[0].job_id, errors[0].detail), (1, job.id, "HTTP 429"))

    def test_other_errors_fail_at_once(self):
        q = self.make(lambda j, c: (_ for _ in ()).throw(yd.DownloadError("private", "This video is private.")), max_attempts=5)
        job, _ = q.add(VID)
        q.start()
        self.assertTrue(q.wait_idle(5))
        self.assertTrue(wait_for(lambda: q.get(job.id).state == S.FAILED))
        got = q.get(job.id)
        self.assertEqual((got.attempts, got.error_kind), (1, "private"))
        self.assertFalse(got.result["retryable"])

    def test_waiting_job_is_not_taken_before_its_time(self):
        now = [1000.0]
        calls = []

        def runner(job, ctx):
            calls.append(now[0])
            if len(calls) == 1:
                raise yd.DownloadError("network", "offline")
            return {}

        q = self.make(runner, clock=lambda: now[0], retry_base=100)
        job, _ = q.add(VID)
        q.start()
        self.assertTrue(wait_for(lambda: len(calls) == 1))
        self.assertTrue(wait_for(lambda: q.get(job.id).not_before == 1100.0))
        got = q.get(job.id)
        self.assertEqual((got.state, got.error_kind), (S.QUEUED, "network"))
        self.assertTrue(q.is_waiting_retry(got))
        time.sleep(0.15)
        self.assertEqual(len(calls), 1)
        now[0] = 1100.5
        self.assertTrue(wait_for(lambda: q.get(job.id).state == S.DONE))
        self.assertEqual(len(calls), 2)

    def test_unexpected_exception_fails_the_job_but_not_the_queue(self):
        def runner(job, ctx):
            if job.input == "aaaaaaaaaa0":
                raise RuntimeError("bug")
            return {}

        q = self.make(runner, max_concurrent=1)
        a, _ = q.add("aaaaaaaaaa0")
        b, _ = q.add("aaaaaaaaaa1")
        with self.assertLogs("app.core.download.queue", level="ERROR"):
            q.start()
            self.assertTrue(q.wait_idle(5))
            self.assertTrue(wait_for(lambda: q.get(b.id).state == S.DONE))
        got = q.get(a.id)
        self.assertEqual((got.state, got.error_kind), (S.FAILED, "other"))
        self.assertIn("bug", got.error)

    def test_bad_input_is_an_input_error(self):
        def runner(job, ctx):
            raise ValueError("cannot download 'x'")

        q = self.make(runner)
        job, _ = q.add("x")
        q.start()
        self.assertTrue(q.wait_idle(5))
        self.assertTrue(wait_for(lambda: q.get(job.id).state == S.FAILED))
        self.assertEqual(q.get(job.id).error_kind, "input")

    def test_user_retry_starts_from_zero(self):
        fail = [True]

        def runner(job, ctx):
            if fail[0]:
                raise yd.DownloadError("unavailable", "gone")
            return {"path": "p"}

        q = self.make(runner)
        job, _ = q.add(VID)
        q.start()
        self.assertTrue(q.wait_idle(5))
        self.assertTrue(wait_for(lambda: q.get(job.id).state == S.FAILED))
        fail[0] = False
        self.assertTrue(q.retry(job.id))
        got = q.get(job.id)
        self.assertEqual((got.state, got.attempts, got.error, got.error_kind, got.result), (S.QUEUED, 0, None, None, {}))
        self.assertTrue(q.wait_idle(5))
        self.assertTrue(wait_for(lambda: q.get(job.id).state == S.DONE))
        self.assertFalse(q.retry(job.id))
        self.assertFalse(q.retry(12345))

    def test_retry_failed_requeues_only_failed(self):
        q = self.make(lambda j, c: {})
        a, _ = q.add("aaaaaaaaaa0")
        b, _ = q.add("aaaaaaaaaa1")
        self.db.execute("UPDATE jobs SET state='failed' WHERE id=?", (a.id,))
        q.cancel(b.id)
        self.assertEqual(q.retry_failed(), 1)
        self.assertEqual((q.get(a.id).state, q.get(b.id).state), (S.QUEUED, S.CANCELLED))


class CancelTest(QueueBase):
    def test_cancel_a_queued_job(self):
        q = self.make(lambda j, c: {})
        job, _ = q.add(VID)
        self.assertEqual(q.cancel(job.id), "cancelled")
        got = q.get(job.id)
        self.assertEqual((got.state, got.error_kind), (S.CANCELLED, "cancelled"))
        self.assertEqual(q.cancel(job.id), "finished")
        self.assertEqual(q.cancel(999), "not found")
        q.start()
        time.sleep(0.1)
        self.assertEqual(q.get(job.id).state, S.CANCELLED)

    def test_cancel_a_running_job(self):
        started = threading.Event()

        def runner(job, ctx):
            started.set()
            while not ctx.cancel.is_set():
                time.sleep(0.005)
            raise yd.DownloadCancelled()

        q = self.make(runner)
        job, _ = q.add(VID)
        q.start()
        self.assertTrue(started.wait(5))
        self.assertEqual(q.cancel(job.id), "cancelling")
        self.assertTrue(q.wait_idle(5))
        self.assertTrue(wait_for(lambda: q.get(job.id).state == S.CANCELLED))
        self.assertEqual(self.states_of(job.id)[-1], ("downloading", "cancelled"))

    def test_error_that_arrives_after_the_cancel_counts_as_cancel(self):
        started = threading.Event()

        def runner(job, ctx):
            started.set()
            ctx.cancel.wait(5)
            raise yd.DownloadError("network", "yt-dlp wrapped the stop")

        q = self.make(runner)
        job, _ = q.add(VID)
        q.start()
        self.assertTrue(started.wait(5))
        q.cancel(job.id)
        self.assertTrue(q.wait_idle(5))
        self.assertTrue(wait_for(lambda: q.get(job.id).state == S.CANCELLED))

    def test_cancel_while_waiting_for_a_retry(self):
        q = self.make(lambda j, c: (_ for _ in ()).throw(yd.DownloadError("network", "offline")), retry_base=300)
        job, _ = q.add(VID)
        q.start()
        self.assertTrue(wait_for(lambda: q.get(job.id).not_before > 0))
        self.assertEqual(q.cancel(job.id), "cancelled")
        self.assertEqual(q.get(job.id).state, S.CANCELLED)
        self.assertTrue(q.wait_idle(2))

    def test_job_running_in_another_program_cannot_be_cancelled_from_here(self):
        q = self.make(lambda j, c: {})
        job, _ = q.add(VID)
        self.db.execute("UPDATE jobs SET state='downloading' WHERE id=?", (job.id,))
        self.assertEqual(q.cancel(job.id), "running elsewhere")

    def test_cancel_all(self):
        started = threading.Event()

        def runner(job, ctx):
            started.set()
            ctx.cancel.wait(5)
            raise yd.DownloadCancelled()

        q = self.make(runner, max_concurrent=1)
        for i in range(3):
            q.add(f"aaaaaaaaaa{i}")
        q.start()
        self.assertTrue(started.wait(5))
        self.assertEqual(q.cancel_all(), 3)
        self.assertTrue(q.wait_idle(5))
        self.assertTrue(wait_for(lambda: q.counts()["cancelled"] == 3))


class CleanupTest(QueueBase):
    def test_remove_only_finished(self):
        q = self.make(lambda j, c: {})
        a, _ = q.add("aaaaaaaaaa0")
        b, _ = q.add("aaaaaaaaaa1")
        q.cancel(b.id)
        self.assertFalse(q.remove(a.id))
        self.assertTrue(q.remove(b.id))
        self.assertFalse(q.remove(b.id))
        self.assertEqual([j.id for j in q.list()], [a.id])

    def test_clear_finished_picks_states(self):
        q = self.make(lambda j, c: {})
        ids = [q.add(f"aaaaaaaaaa{i}")[0].id for i in range(4)]
        self.db.execute("UPDATE jobs SET state='done' WHERE id=?", (ids[0],))
        self.db.execute("UPDATE jobs SET state='failed' WHERE id=?", (ids[1],))
        q.cancel(ids[2])
        self.assertEqual(q.clear_finished(), 1)
        self.assertEqual(q.clear_finished([S.FAILED, S.CANCELLED, S.QUEUED]), 2)
        self.assertEqual([j.id for j in q.list()], [ids[3]])
        self.assertEqual(q.clear_finished([]), 0)


class RestartTest(QueueBase):
    def test_jobs_left_running_by_a_crash_continue(self):
        out = Path(tempfile.mkdtemp())
        stale = out / ".utabako-work" / f"{VID}-deadbeef"
        stale.mkdir(parents=True)
        (stale / f"{VID}.webm.part").write_bytes(b"half")
        q = self.make(lambda j, c: {"ok": True})
        job, _ = q.add(VID, {"out": str(out)})
        self.db.execute("UPDATE jobs SET state='downloading', attempts=1 WHERE id=?", (job.id,))
        q.start()
        self.assertTrue(q.wait_idle(5))
        self.assertTrue(wait_for(lambda: q.get(job.id).state == S.DONE))
        self.assertEqual(q.get(job.id).attempts, 1)
        self.assertFalse((out / ".utabako-work").exists())
        self.assertIn(("downloading", "queued"), self.states_of(job.id))

    def test_stop_puts_running_jobs_back_and_they_finish_next_time(self):
        started = threading.Event()

        def slow(job, ctx):
            started.set()
            ctx.cancel.wait(10)
            raise yd.DownloadCancelled()

        q1 = self.make(slow)
        job, _ = q1.add(VID)
        q1.start()
        self.assertTrue(started.wait(5))
        q1.stop(timeout=5)
        got = q1.get(job.id)
        self.assertEqual((got.state, got.attempts, got.error), (S.QUEUED, 0, None))
        q2 = self.make(lambda j, c: {"path": "done.mp3"})
        q2.start()
        self.assertTrue(q2.wait_idle(5))
        self.assertTrue(wait_for(lambda: q2.get(job.id).state == S.DONE))

    def test_stop_during_an_error_still_requeues(self):
        started = threading.Event()

        def runner(job, ctx):
            started.set()
            ctx.cancel.wait(10)
            raise yd.DownloadError("network", "connection closed while stopping")

        q = self.make(runner)
        job, _ = q.add(VID)
        q.start()
        self.assertTrue(started.wait(5))
        q.stop(timeout=5)
        self.assertEqual(q.get(job.id).state, S.QUEUED)

    def test_second_program_cannot_run_the_queue(self):
        lock = Path(tempfile.mkdtemp()) / "queue.lock"
        q1 = self.make(lambda j, c: {}, lock_path=lock)
        q2 = self.make(lambda j, c: {}, lock_path=lock)
        q1.start()
        with self.assertRaises(qm.QueueBusy):
            q2.start()
        q1.stop(timeout=3)
        q2.start()
        job, _ = q2.add(VID)
        self.assertTrue(q2.wait_idle(5))

    def test_start_twice_is_harmless(self):
        q = self.make(lambda j, c: {})
        q.start()
        q.start()
        job, _ = q.add(VID)
        self.assertTrue(q.wait_idle(5))


class DownloadRunnerTest(QueueBase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(yd.shutil, "which", lambda name: "/usr/bin/ffmpeg")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.out = Path(tempfile.mkdtemp()) / "music"
        self.settings = settings_mod.Settings()

    def run_queue(self, script, inputs, options=None, **kw):
        factory = make_factory(script)
        runner = qm.make_download_runner(self.settings, ydl_factory=factory, min_interval=0)
        q = self.make(runner, **kw)
        jobs = [q.add(text, {"out": str(self.out), **(options or {})})[0] for text in inputs]
        q.start()
        self.assertTrue(q.wait_idle(10))
        for j in jobs:
            wait_for(lambda j=j: q.get(j.id).state.finished or q.get(j.id).state == S.QUEUED)
        return q, jobs, factory

    def test_downloads_through_the_queue(self):
        q, (job,), factory = self.run_queue(good_script(), [VID], {"name": "Rick - Never"})
        got = q.get(job.id)
        self.assertEqual(got.state, S.DONE)
        self.assertEqual(Path(got.result["path"]), self.out / "Rick - Never.mp3")
        self.assertTrue((self.out / "Rick - Never.mp3").is_file())
        self.assertEqual(got.result["title"], "Never Gonna")
        self.assertEqual(factory.calls, [f"https://www.youtube.com/watch?v={VID}"])
        self.assertEqual([p.name for p in self.out.iterdir()], ["Rick - Never.mp3"])
        stages = [e.stage for e in self.events if isinstance(e, JobProgress)]
        self.assertIn("downloading", stages)
        self.assertEqual(stages[-1], "done")

    def test_format_comes_from_options_or_settings(self):
        q, (job,), _ = self.run_queue(good_script("m4a"), [VID], {"format": "m4a"})
        self.assertTrue(q.get(job.id).result["path"].endswith(".m4a"))

    def test_network_failure_is_retried_through_the_real_error_classifier(self):
        attempts = []

        def script(options, url):
            attempts.append(1)
            if len(attempts) == 1:
                raise Exception("ERROR: Unable to download webpage: <urlopen error [Errno 11001] getaddrinfo failed>")
            return good_script()(options, url)

        q, (job,), _ = self.run_queue(script, [VID], max_attempts=3)
        got = q.get(job.id)
        self.assertEqual((got.state, got.attempts), (S.DONE, 2))

    def test_private_video_fails_without_retry(self):
        def script(options, url):
            raise Exception("ERROR: [youtube] x: Private video. Sign in if you've been granted access")

        q, (job,), _ = self.run_queue(script, [VID], max_attempts=3)
        got = q.get(job.id)
        self.assertEqual((got.state, got.attempts, got.error_kind), (S.FAILED, 1, "private"))
        self.assertFalse(self.out.exists() and any(p for p in self.out.iterdir() if p.name != ".utabako-work"))

    def test_cancelled_download_leaves_nothing(self):
        started = threading.Event()

        def script(options, url):
            started.set()
            for _ in range(500):
                for hook in options["progress_hooks"]:
                    hook({"status": "downloading", "downloaded_bytes": 1, "total_bytes": 1000})
                time.sleep(0.01)
            raise AssertionError("cancel was not noticed")

        factory = make_factory(script)
        q = self.make(qm.make_download_runner(self.settings, ydl_factory=factory, min_interval=0))
        job, _ = q.add(VID, {"out": str(self.out)})
        q.start()
        self.assertTrue(started.wait(5))
        q.cancel(job.id)
        self.assertTrue(q.wait_idle(5))
        self.assertTrue(wait_for(lambda: q.get(job.id).state == S.CANCELLED))
        self.assertEqual([p for p in self.out.rglob("*") if p.is_file()], [])

    def test_two_jobs_with_the_same_file_name_do_not_overwrite_each_other(self):
        q, jobs, _ = self.run_queue(good_script(data=b"x" * 20), [VID, "aaaaaaaaaa2"], {"name": "Same"}, max_concurrent=2)
        paths = sorted(Path(q.get(j.id).result["path"]).name for j in jobs)
        self.assertEqual(paths, ["Same (2).mp3", "Same.mp3"])

    def test_skip_option_needs_no_network(self):
        self.out.mkdir(parents=True)
        (self.out / "Have.mp3").write_bytes(b"old")
        q, (job,), factory = self.run_queue(good_script(), [VID], {"name": "Have", "exists": "skip"})
        self.assertEqual(q.get(job.id).state, S.DONE)
        self.assertTrue(q.get(job.id).result["skipped"])
        self.assertEqual(factory.calls, [])

    def test_playlist_input_fails_as_input_error(self):
        q, (job,), _ = self.run_queue(good_script(), ["https://www.youtube.com/playlist?list=PLabcdefghijk123"])
        got = q.get(job.id)
        self.assertEqual((got.state, got.error_kind), (S.FAILED, "input"))


@unittest.skipUnless(HAS_YTDLP and HAS_FFMPEG, "needs yt-dlp and ffmpeg")
class RealQueueTest(unittest.TestCase):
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
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(cls.tmp, True)

    def setUp(self):
        _Handler.slow = False
        self.out = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.out, True)
        self.db = Cache(":memory:")
        self.addCleanup(self.db.close)
        self.bus = EventBus()
        self.events = []
        self.bus.subscribe(self.events.append)
        self.q = qm.JobQueue(self.db, qm.make_download_runner(settings_mod.Settings(), min_interval=0), bus=self.bus,
                             max_concurrent=2, max_attempts=2, retry_base=0.05, poll=0.02)
        self.addCleanup(self.q.stop, 5)

    def add(self, n, **opts):
        return self.q.add(f"{self.base}/tone.ogg?n={n}", {"out": str(self.out), "name": f"real {n}", "allow_any_url": True, **opts})[0]

    def test_three_real_downloads_two_at_a_time(self):
        jobs = [self.add(n, format="mp3" if n != 2 else "m4a") for n in (1, 2, 3)]
        self.q.start()
        self.assertTrue(self.q.wait_idle(60))
        self.assertTrue(wait_for(lambda: self.q.counts()["done"] == 3, 10))
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["real 1.mp3", "real 2.m4a", "real 3.mp3"])
        for j in jobs:
            self.assertGreater(self.q.get(j.id).result["size"], 10_000)
        running = peak = 0
        for e in self.events:
            if isinstance(e, JobStateChanged):
                running += (e.new == "downloading") - (e.old == "downloading")
                peak = max(peak, running)
        self.assertEqual(peak, 2)

    def test_real_cancel_through_the_queue_leaves_no_file(self):
        _Handler.slow = True
        job = self.add(1)
        self.q.start()
        self.assertTrue(wait_for(lambda: (self.q.live(job.id) or {}).get("downloaded", 0) or 0 > 0, 20))
        self.assertEqual(self.q.cancel(job.id), "cancelling")
        self.assertTrue(self.q.wait_idle(30))
        self.assertTrue(wait_for(lambda: self.q.get(job.id).state == S.CANCELLED, 10))
        self.assertEqual([p for p in self.out.rglob("*") if p.is_file()], [])

    def test_unreachable_server_is_retried_then_fails(self):
        job = self.q.add("http://127.0.0.1:9/none.ogg", {"out": str(self.out), "allow_any_url": True})[0]
        self.q.start()
        self.assertTrue(self.q.wait_idle(60))
        self.assertTrue(wait_for(lambda: self.q.get(job.id).state == S.FAILED, 10))
        got = self.q.get(job.id)
        if got.error_kind == "network":
            self.assertEqual(got.attempts, 2)
        else:
            self.assertEqual(got.attempts, 1)
        self.assertEqual([p for p in self.out.rglob("*") if p.is_file()], [])


class QueueSettingsTest(unittest.TestCase):
    def test_defaults_and_ranges(self):
        s = settings_mod.Settings()
        self.assertEqual((s.max_concurrent_downloads, s.queue_max_attempts, s.queue_retry_delay), (2, 3, 30.0))
        self.assertEqual(settings_mod.Settings.coerce("max_concurrent_downloads", "3"), 3)
        with self.assertRaises(settings_mod.SettingsError):
            settings_mod.Settings.coerce("max_concurrent_downloads", "9")
        with self.assertRaises(settings_mod.SettingsError):
            settings_mod.Settings.coerce("queue_max_attempts", "0")


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(list(argv))
    return code, out.getvalue(), err.getvalue()


class QueueCliTest(TempHome):
    def test_add_list_status_cancel_retry_clear(self):
        code, out, _ = run("queue", "add", VID, "https://youtu.be/aaaaaaaaaab?list=PLabc", "--format", "m4a")
        self.assertEqual(code, 0)
        self.assertEqual(out.count("added:"), 2)
        code, out, _ = run("queue", "add", VID)
        self.assertIn("already in the queue", out)
        code, out, _ = run("queue", "list")
        self.assertIn(VID, out)
        self.assertIn("queued", out)
        code, out, _ = run("queue", "status")
        self.assertIn("queued 2", out)
        self.assertEqual(run("queue", "cancel", "1")[0], 0)
        _, out, _ = run("queue", "list", "--state", "cancelled")
        self.assertIn(VID, out)
        self.assertEqual(run("queue", "retry", "1")[0], 0)
        self.assertEqual(run("queue", "retry", "2")[0], 1)
        self.assertEqual(run("queue", "cancel", "all")[0], 0)
        _, out, _ = run("queue", "clear", "--cancelled")
        self.assertIn("removed 2", out)
        self.assertIn("empty", run("queue", "status")[1])

    def test_add_stores_the_options(self):
        jf = Path(self.home) / "q.json"
        run("queue", "add", VID, "--name", "A - B", "--exists", "skip", "--out", str(Path(self.home) / "m"))
        run("queue", "list", "--json", str(jf))
        data = json.loads(jf.read_text(encoding="utf-8"))
        self.assertEqual(data[0]["options"]["name"], "A - B")
        self.assertEqual(data[0]["options"]["exists"], "skip")
        self.assertEqual(data[0]["options"]["format"], "mp3")

    def test_add_refuses_what_cannot_be_downloaded(self):
        code, _, err = run("queue", "add", "--download-only", "hello world", VID)
        self.assertEqual(code, 1)
        self.assertIn("skipped", err)
        self.assertIn("1", run("queue", "status")[1])
        self.assertEqual(run("queue", "add", VID, "aaaaaaaaaa2", "--name", "x")[0], 2)

    def test_run_with_a_fake_runner(self):
        from app.core.download import queue as qmod

        def fake_runner(settings, **kw):
            def runner(job, ctx):
                ctx.report("downloading", 100.0, "")
                if job.input.startswith("bbbb"):
                    raise yd.DownloadError("private", "This video is private.")
                return {"path": f"{job.input}.mp3"}
            return runner

        run("queue", "add", "--download-only", VID, "bbbbbbbbbb1")
        with mock.patch.object(qmod, "make_download_runner", fake_runner), \
                mock.patch("app.cli.main._download_tools", lambda s, a=None: (None, None)):
            code, _, err = run("queue", "run", "--jobs", "1")
        self.assertEqual(code, 1)
        self.assertIn("done 1, failed 1", err)
        self.assertIn("This video is private.", err)
        _, out, _ = run("queue", "list")
        self.assertIn(f"{VID}.mp3", out)
        self.assertIn("[private]", out)
        self.assertEqual(run("queue", "retry", "failed")[0], 0)
        with mock.patch.object(qmod, "make_download_runner", fake_runner), \
                mock.patch("app.cli.main._download_tools", lambda s, a=None: (None, None)):
            code, _, err = run("queue", "run")
        self.assertEqual(code, 1)

    def test_run_on_an_empty_queue(self):
        with mock.patch("app.cli.main._download_tools", lambda s, a=None: (None, None)):
            code, _, err = run("queue", "run")
        self.assertEqual(code, 0)
        self.assertIn("done 0, failed 0", err)

    def test_run_refuses_when_another_program_holds_the_queue(self):
        from app.core import paths

        other = qm._ProcessLock(paths.data_dir() / "queue.lock")
        self.assertTrue(other.acquire())
        try:
            with mock.patch("app.cli.main._download_tools", lambda s, a=None: (None, None)):
                code, _, err = run("queue", "run")
        finally:
            other.release()
        self.assertEqual(code, 1)
        self.assertIn("already running the queue", err)


if __name__ == "__main__":
    unittest.main()
