import unittest

from app.core.cache import Cache
from tests.helpers import TempHome


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class CacheTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.c = Cache(":memory:", now=self.clock)

    def tearDown(self):
        self.c.close()

    def test_put_get_unicode(self):
        self.c.put("lyrics_cache", "k", {"title": "千本桜", "n": [1, 2]})
        self.assertEqual(self.c.get("lyrics_cache", "k"), {"title": "千本桜", "n": [1, 2]})

    def test_missing_key_is_none(self):
        self.assertIsNone(self.c.get("http_cache", "nope"))

    def test_ttl_expiry(self):
        self.c.put("http_cache", "k", "v", ttl=10)
        self.clock.t += 5
        self.assertEqual(self.c.get("http_cache", "k"), "v")
        self.clock.t += 6
        self.assertIsNone(self.c.get("http_cache", "k"))

    def test_no_ttl_never_expires(self):
        self.c.put("meta_cache", "k", 1)
        self.clock.t += 10**9
        self.assertEqual(self.c.get("meta_cache", "k"), 1)

    def test_purge_expired(self):
        self.c.put("http_cache", "a", 1, ttl=1)
        self.c.put("http_cache", "b", 2)
        self.clock.t += 5
        self.assertEqual(self.c.purge_expired(), 1)
        self.assertEqual(self.c.get("http_cache", "b"), 2)

    def test_overwrite(self):
        self.c.put("meta_cache", "k", 1)
        self.c.put("meta_cache", "k", 2)
        self.assertEqual(self.c.get("meta_cache", "k"), 2)

    def test_clear_one_and_all(self):
        self.c.put("http_cache", "a", 1)
        self.c.put("meta_cache", "b", 2)
        self.c.clear("http_cache")
        self.assertIsNone(self.c.get("http_cache", "a"))
        self.assertEqual(self.c.get("meta_cache", "b"), 2)
        self.c.clear()
        self.assertIsNone(self.c.get("meta_cache", "b"))

    def test_unknown_table_rejected(self):
        with self.assertRaises(ValueError):
            self.c.put("users; DROP TABLE jobs", "k", 1)

    def test_stats_lists_all_tables(self):
        self.assertEqual(set(self.c.stats()), {"http_cache", "lyrics_cache", "meta_cache", "jobs", "library"})


class CachePersistenceTest(TempHome):
    def test_data_survives_reopen(self):
        from app.core import paths

        with Cache(paths.cache_path()) as c:
            c.put("lyrics_cache", "k", "v")
        with Cache(paths.cache_path()) as c:
            self.assertEqual(c.get("lyrics_cache", "k"), "v")


if __name__ == "__main__":
    unittest.main()
