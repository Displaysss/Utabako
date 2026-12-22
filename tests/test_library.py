import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from app.core import library
from app.core.cache import Cache
from app.core.tagger.common import TagBundle


class LibraryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.cache = Cache(self.dir / "c.db")
        self.addCleanup(self.cache.close)
        self.song = self.dir / "a.mp3"
        self.song.write_bytes(b"x")
        self.tags = TagBundle(title="Song", artist="Miku", lyrics="[00:01.00]la")
        patcher = mock.patch.object(library, "handler_for", lambda p: SimpleNamespace(read=lambda _p: self.tags))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_scan_filter_and_remove(self):
        self.assertEqual(library.rescan(self.cache, self.dir)["read"], 1)
        self.assertEqual(library.rescan(self.cache, self.dir)["read"], 0)
        self.assertEqual(len(library.rows(self.cache, "miku", "synced")), 1)
        self.assertEqual(library.rows(self.cache, state="none"), [])
        library.rescan(self.cache, self.dir / "unplugged")
        self.assertEqual(len(library.rows(self.cache)), 1)
        self.song.unlink()
        self.assertEqual(library.rescan(self.cache, self.dir)["removed"], 1)

    def test_refetch_keeps_timed_lyrics(self):
        found = SimpleNamespace(found=True, doc=SimpleNamespace(synced=False))
        svc = SimpleNamespace(resolver=SimpleNamespace(resolve=lambda q, use_cache: found))
        self.assertIn("kept", library.refetch(svc, self.cache, str(self.song), self.dir))

    def test_needs_review_flag_and_clear(self):
        library.rescan(self.cache, self.dir)
        result = '{"path": "%s", "sync": {"needs_review": true}}' % self.song.as_posix()
        self.cache._db.execute("INSERT INTO jobs(state,input,result_json,created_at,updated_at) VALUES('done','x',?,0,0)", (result,))
        self.assertEqual(len(library.rows(self.cache, state="review")), 1)
        library.mark_reviewed(self.cache, str(self.song))
        self.assertEqual(library.rows(self.cache, state="review"), [])
