import os
import unittest
from pathlib import Path

from app.core import paths
from tests.helpers import TempHome


class PathsTest(TempHome):
    def test_env_override_wins(self):
        self.assertEqual(paths.data_dir(), Path(self.home))

    def test_files_live_in_data_dir(self):
        self.assertEqual(paths.settings_path().parent, Path(self.home))
        self.assertEqual(paths.cache_path().name, "cache.db")

    def test_log_dir_is_created(self):
        self.assertTrue(paths.log_dir().is_dir())

    def test_default_output_dir_name(self):
        self.assertEqual(paths.default_output_dir().name, "Utabako")


if __name__ == "__main__":
    unittest.main()
