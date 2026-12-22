import threading
import unittest

from app.core.events import ErrorEvent, EventBus, JobProgress, JobStateChanged


class EventBusTest(unittest.TestCase):
    def test_typed_subscription_only_gets_that_type(self):
        bus, got = EventBus(), []
        bus.subscribe(got.append, JobProgress)
        bus.publish(JobProgress(1, "download", 10))
        bus.publish(JobStateChanged(1, "queued", "downloading"))
        self.assertEqual(len(got), 1)

    def test_wildcard_gets_everything(self):
        bus, got = EventBus(), []
        bus.subscribe(got.append)
        bus.publish(JobProgress(1, "x", 1))
        bus.publish(ErrorEvent(None, "boom"))
        self.assertEqual(len(got), 2)

    def test_unsubscribe(self):
        bus, got = EventBus(), []
        off = bus.subscribe(got.append)
        off()
        bus.publish(JobProgress(1, "x", 1))
        self.assertEqual(got, [])

    def test_bad_handler_does_not_break_others(self):
        bus, got = EventBus(), []
        bus.subscribe(lambda e: 1 / 0)
        bus.subscribe(got.append)
        with self.assertLogs("app.core.events", level="ERROR"):
            bus.publish(JobProgress(1, "x", 1))
        self.assertEqual(len(got), 1)

    def test_publish_from_threads(self):
        bus, got = EventBus(), []
        bus.subscribe(got.append)
        ts = [threading.Thread(target=lambda i=i: bus.publish(JobProgress(i, "x", i))) for i in range(20)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(len(got), 20)

    def test_events_are_immutable(self):
        with self.assertRaises(Exception):
            JobProgress(1, "x", 1).percent = 5


if __name__ == "__main__":
    unittest.main()
