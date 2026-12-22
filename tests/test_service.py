import threading
import time
import unittest
from pathlib import Path

from app.core import cache as cache_mod
from app.core import settings as settings_mod
from app.core.events import ErrorEvent, JobProgress, JobStateChanged, SettingsChanged
from app.core.models import JobState, TrackMeta
from app.core.service import AddResult, CoreService, JobRow, QueueStatus, job_row
from tests.helpers import TempHome


def ok_runner(job, ctx):
    ctx.set_meta(TrackMeta(title="Senbonzakura", artists=["Kurousa-P"]))
    ctx.report("downloading", 40.0, "half")
    ctx.set_state(JobState.TAGGING)
    return {"path": str(Path(ctx.job.options["out"]) / "song.mp3"), "warnings": ["w1"], "sync": {"needs_review": True}}


class ServiceBase(TempHome):
    def make(self, runner=ok_runner, **kw) -> CoreService:
        s = settings_mod.Settings(output_dir=str(Path(self.home) / "music"))
        svc = CoreService(s, cache=cache_mod.Cache(":memory:"), runner=runner, lock_path=Path(self.home) / "q.lock",
                          persist_settings=False, retry_base=0.01, **kw)
        svc.open()
        self.addCleanup(svc.close)
        return svc


class AddingTest(ServiceBase):
    def test_add_uses_default_options_and_skips_empty(self):
        svc = self.make()
        res = svc.add_inputs(["Kurousa-P - Senbonzakura", "  ", ""])
        self.assertEqual(len(res), 1)
        self.assertTrue(res[0].ok and res[0].created)
        self.assertEqual(res[0].job.options["format"], "mp3")
        self.assertTrue(res[0].job.options["out"].endswith("music"))

    def test_explicit_options_win_and_none_is_ignored(self):
        svc = self.make()
        job = svc.add_inputs(["a - b"], {"format": "m4a", "exists": None})[0].job
        self.assertEqual(job.options["format"], "m4a")
        self.assertNotIn("exists", job.options)

    def test_refused_input_says_why(self):
        svc = self.make()
        res = svc.add_inputs(["https://www.youtube.com/playlist?list=PLabcdefghijk123456"])
        self.assertFalse(res[0].ok)
        self.assertIn("playlist", res[0].error)
        self.assertEqual(svc.jobs(), [])

    def test_duplicate_is_not_added_twice(self):
        svc = self.make()
        first = svc.add_inputs(["a - b"])[0]
        second = svc.add_inputs(["a - b"])[0]
        self.assertTrue(first.created)
        self.assertFalse(second.created)
        self.assertEqual(second.job.id, first.job.id)
        self.assertEqual(len(svc.jobs()), 1)
        self.assertEqual(len(svc.add_inputs(["a - b"], dedupe=False)), 1)
        self.assertEqual(len(svc.jobs()), 2)


class RunningTest(ServiceBase):
    def test_job_runs_and_events_arrive_in_order(self):
        svc = self.make()
        seen = []
        svc.bus.subscribe(seen.append)
        self.assertTrue(svc.start())
        job = svc.add_inputs(["a - b"])[0].job
        self.assertTrue(svc.queue.wait_idle(10))
        row = svc.job(job.id)
        self.assertEqual(row.state, "done")
        self.assertEqual(row.title, "Senbonzakura")
        self.assertEqual(row.artist, "Kurousa-P")
        self.assertTrue(row.path.endswith("song.mp3"))
        self.assertTrue(row.needs_review)
        self.assertEqual(row.warnings, ("w1",))
        states = [e.new for e in seen if isinstance(e, JobStateChanged)]
        self.assertEqual(states, ["queued", "downloading", "tagging", "done"])
        self.assertTrue(any(isinstance(e, JobProgress) and e.percent == 40.0 for e in seen))

    def test_failed_job_row_carries_the_error(self):
        def boom(job, ctx):
            raise ValueError("no good")

        svc = self.make(boom)
        svc.start()
        svc.add_inputs(["a - b"])
        svc.queue.wait_idle(10)
        row = svc.jobs()[0]
        self.assertEqual(row.state, "failed")
        self.assertIn("no good", row.error)
        self.assertEqual(svc.status().failed, 1)

    def test_pipeline_is_built_only_when_the_first_job_runs(self):
        built = []

        def factory():
            built.append(1)
            return ok_runner

        svc = self.make(runner=None, runner_factory=factory)
        svc.start()
        time.sleep(0.2)
        self.assertEqual(built, [])
        svc.add_inputs(["a - b"])
        svc.add_inputs(["c - d"])
        svc.queue.wait_idle(10)
        self.assertEqual(built, [1])

    def test_cancel_a_waiting_job_and_retry_it(self):
        svc = self.make()
        job = svc.add_inputs(["a - b"])[0].job
        self.assertEqual(svc.cancel(job.id), "cancelled")
        self.assertEqual(svc.job(job.id).state, "cancelled")
        self.assertTrue(svc.retry(job.id))
        self.assertEqual(svc.job(job.id).state, "queued")

    def test_clear_finished_keeps_failed_unless_asked(self):
        svc = self.make()
        a = svc.add_inputs(["a - b"])[0].job
        b = svc.add_inputs(["c - d"])[0].job
        svc.cancel(a.id)
        svc.queue._set(b.id, JobState.FAILED, error="x")
        self.assertEqual(svc.clear_finished(), 1)
        self.assertEqual([r.id for r in svc.jobs()], [b.id])
        self.assertEqual(svc.clear_finished(failed=True), 1)
        self.assertEqual(svc.jobs(), [])

    def test_remove_only_finished_jobs(self):
        svc = self.make()
        job = svc.add_inputs(["a - b"])[0].job
        self.assertFalse(svc.remove(job.id))
        svc.cancel(job.id)
        self.assertTrue(svc.remove(job.id))

    def test_has_active_jobs_while_a_job_runs(self):
        gate, started = threading.Event(), threading.Event()

        def slow(job, ctx):
            started.set()
            gate.wait(10)
            return {}

        svc = self.make(slow)
        svc.start()
        self.assertFalse(svc.has_active_jobs())
        svc.add_inputs(["a - b"])
        self.assertTrue(started.wait(5))
        self.assertTrue(svc.has_active_jobs())
        self.assertEqual(svc.status().running, 1)
        gate.set()
        svc.queue.wait_idle(10)
        self.assertFalse(svc.has_active_jobs())

    def test_pause_and_resume(self):
        svc = self.make()
        svc.start()
        svc.pause()
        self.assertTrue(svc.paused)
        job = svc.add_inputs(["a - b"])[0].job
        time.sleep(0.3)
        self.assertEqual(svc.job(job.id).state, "queued")
        self.assertIn("paused", svc.status().summary())
        svc.resume()
        svc.queue.wait_idle(10)
        self.assertEqual(svc.job(job.id).state, "done")

    def test_second_program_cannot_take_the_queue(self):
        first = self.make()
        self.assertTrue(first.start())
        second = CoreService(settings_mod.Settings(), cache=cache_mod.Cache(":memory:"), runner=ok_runner,
                             lock_path=Path(self.home) / "q.lock", persist_settings=False)
        second.open()
        self.addCleanup(second.close)
        self.assertFalse(second.start())
        self.assertIn("another Utabako", second.busy_reason)
        self.assertFalse(second.status().owner)
        self.assertTrue(second.add_inputs(["a - b"])[0].ok)
        self.assertIn("another Utabako", __import__("app.gui.format", fromlist=["x"]).status_line(second.status()))


class SettingsTest(ServiceBase):
    def test_update_validates_saves_applies_and_announces(self):
        path = Path(self.home) / "settings.json"
        svc = CoreService(settings_mod.Settings(), cache=cache_mod.Cache(":memory:"), runner=ok_runner,
                          lock_path=Path(self.home) / "q.lock", settings_path=path)
        svc.open()
        self.addCleanup(svc.close)
        seen = []
        svc.bus.subscribe(seen.append, SettingsChanged)
        changed = svc.update_settings(max_concurrent_downloads="3", theme="light")
        self.assertEqual(set(changed), {"max_concurrent_downloads", "theme"})
        self.assertEqual(svc.queue.max_concurrent, 3)
        self.assertEqual(settings_mod.load(path).theme, "light")
        self.assertEqual(len(seen), 1)
        self.assertEqual(svc.update_settings(theme="light"), ())
        self.assertEqual(len(seen), 1)

    def test_bad_value_changes_nothing(self):
        svc = self.make()
        with self.assertRaises(settings_mod.SettingsError):
            svc.update_settings(theme="light", max_concurrent_downloads=99)
        self.assertEqual(svc.settings.theme, "dark")
        with self.assertRaises(settings_mod.SettingsError):
            svc.update_settings(no_such_setting=1)


class RowsTest(unittest.TestCase):
    def test_status_summary(self):
        self.assertEqual(QueueStatus({}).summary(), "Queue idle")
        st = QueueStatus({"downloading": 1, "syncing": 1, "queued": 3})
        self.assertEqual((st.running, st.waiting), (2, 3))
        self.assertEqual(st.summary(), "2 running · 3 waiting")

    def test_row_title_falls_back_to_the_input(self):
        row = JobRow(1, "千本桜 黒うさP", "", "", "queued")
        self.assertEqual(row.display_title, "千本桜 黒うさP")
        self.assertFalse(row.finished)

    def test_done_job_has_no_error_text(self):
        from app.core.models import Job

        job = Job(input="x", id=1, state=JobState.DONE, error="old failure")
        self.assertEqual(job_row(job).error, "")


if __name__ == "__main__":
    unittest.main()
