import unittest

from app.core.lyrics.base import Candidate, Provider, ProviderRegistry, TrackQuery
from app.core.models import LyricsDoc, TrackMeta


class Fake(Provider):
    def __init__(self, name, priority=100, enabled=True, supports=True):
        self.name, self.priority, self.enabled, self._supports = name, priority, enabled, supports

    def search(self, query):
        return []

    def fetch(self, candidate):
        return LyricsDoc()

    def supports(self, query):
        return self._supports


class RegistryTest(unittest.TestCase):
    def test_sorted_by_priority_then_name(self):
        r = ProviderRegistry()
        for p in (Fake("lrclib", 3), Fake("vocadb", 1), Fake("wiki", 2), Fake("alpha", 3)):
            r.register(p)
        self.assertEqual(r.names(), ["vocadb", "wiki", "alpha", "lrclib"])

    def test_duplicate_name_rejected(self):
        r = ProviderRegistry()
        r.register(Fake("a"))
        with self.assertRaises(ValueError):
            r.register(Fake("a"))

    def test_nameless_provider_rejected(self):
        with self.assertRaises(ValueError):
            ProviderRegistry().register(Fake(""))

    def test_disabled_providers_are_skipped(self):
        r = ProviderRegistry()
        r.register(Fake("a"))
        r.register(Fake("b", enabled=False))
        self.assertEqual([p.name for p in r.active()], ["a"])

    def test_supports_filter(self):
        r = ProviderRegistry()
        r.register(Fake("a"))
        r.register(Fake("b", supports=False))
        self.assertEqual([p.name for p in r.active(TrackQuery.simple("x", "y"))], ["a"])
        self.assertEqual(len(r.active()), 2)

    def test_get_and_unregister(self):
        r = ProviderRegistry()
        r.register(Fake("a"))
        self.assertEqual(r.get("a").name, "a")
        r.unregister("a")
        with self.assertRaises(KeyError):
            r.get("a")

    def test_abstract_provider_cannot_be_instantiated(self):
        with self.assertRaises(TypeError):
            Provider()


class QueryTest(unittest.TestCase):
    def test_from_meta_orders_and_dedupes_artists(self):
        meta = TrackMeta(title="Senbonzakura", artists=["Kurousa-P"],
                         producers=["Kurousa-P"], vocalists=["Hatsune Miku"], duration=242, album="A")
        q = TrackQuery.from_meta(meta, title_aliases=["千本桜", "senbonzakura"], artist_aliases=["黒うさP"])
        self.assertEqual(q.titles, ["Senbonzakura", "千本桜"])
        self.assertEqual(q.artists, ["Kurousa-P", "黒うさP", "Hatsune Miku"])
        self.assertEqual((q.duration, q.album, q.title, q.artist), (242, "A", "Senbonzakura", "Kurousa-P"))

    def test_key_uses_first_title_and_artist(self):
        self.assertEqual(TrackQuery.simple("Kurousa-P", "Senbonzakura").key, "kurousa p|senbonzakura")

    def test_candidate_roundtrip_and_unknown_keys(self):
        c = Candidate("lrclib", "7", "T", "A", "Al", 10.0, True, {"id": 7})
        self.assertEqual(Candidate.from_dict(c.to_dict()), c)
        self.assertEqual(Candidate.from_dict({"provider": "p", "id": "1", "title": "t", "zzz": 1}).title, "t")


if __name__ == "__main__":
    unittest.main()
