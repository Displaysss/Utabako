import os
import tempfile
import unittest

from app.core.logging_setup import shutdown_logging


class TempHome(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = self._tmp.name
        self._old = os.environ.get("UTABAKO_HOME")
        os.environ["UTABAKO_HOME"] = self.home

    def tearDown(self):
        shutdown_logging()
        if self._old is None:
            os.environ.pop("UTABAKO_HOME", None)
        else:
            os.environ["UTABAKO_HOME"] = self._old
        self._tmp.cleanup()
