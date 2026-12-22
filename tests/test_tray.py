import unittest

from app.core.service import QueueStatus
from app.gui.traylogic import tray_message


def status(**counts):
    return QueueStatus(counts=counts)


class TrayMessageTest(unittest.TestCase):
    def test_finish_and_failure_are_announced_once(self):
        self.assertIsNone(tray_message(None, status()))
        self.assertEqual(tray_message(status(downloading=1), status(done=1)), "Queue finished.")
        self.assertEqual(tray_message(status(downloading=1), status(failed=1)), "Queue finished. A song failed.")
        self.assertIsNone(tray_message(status(done=1), status(done=1)))
