import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.core.lyrics.romaji_process import ProcessReader

FAKE = """
class kakasi:
    def convert(self, text):
        return [{"orig": text, "hepburn": "romaji"}]
"""


class ProcessReaderTest(unittest.TestCase):
    def test_converts_in_a_child_that_close_ends(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "pykakasi.py").write_text(FAKE, encoding="utf-8")
            with mock.patch.dict(os.environ, {"PYTHONPATH": folder}):
                reader = ProcessReader()
                self.addCleanup(reader.close)
                self.assertEqual(reader.convert("今"), "romaji")
                child = reader._child
                reader.close()
                self.assertEqual(child.returncode, 0)
                self.assertEqual(reader.convert("君"), "kimi")
                reader.close()


class WrapperTest(unittest.TestCase):
    def test_the_pipeline_wrapper_passes_close_on(self):
        from app.core.pipeline import _LockedReader

        inner = mock.Mock()
        _LockedReader(inner).close()
        inner.close.assert_called_once_with()
