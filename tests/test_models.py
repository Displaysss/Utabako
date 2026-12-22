import unittest

from app.core.models import (Job, JobState, LyricLine, LyricsDoc, TrackMeta,
                             normalize_text, track_key)


class ModelsTest(unittest.TestCase):
    def test_track_meta_defaults(self):
        m = TrackMeta(title="Senbonzakura")
        self.assertEqual((m.artists, m.producers, m.vocalists, m.source_kind), ([], [], [], "other"))

    def test_track_meta_roundtrip_with_vocaloid_fields(self):
        m = TrackMeta(title="千本桜", artists=["Kurousa-P"], producers=["Kurousa-P"],
                      vocalists=["Hatsune Miku"], album="Senbonzakura", year=2011, vocadb_id=1)
        self.assertEqual(TrackMeta.from_dict(m.to_dict()), m)

    def test_track_meta_from_dict_ignores_unknown_keys(self):
        m = TrackMeta.from_dict({"title": "x", "future_field": 1})
        self.assertEqual(m.title, "x")

    def test_artist_line(self):
        self.assertEqual(TrackMeta(title="x", artists=["A", "B"]).artist_line, "A, B")

    def test_lyrics_doc_roundtrip_keeps_unsynced_lines(self):
        doc = LyricsDoc(
            lines=[LyricLine(12.4, "原文", "romaji", "english"), LyricLine(None, "no time")],
            synced=False, source="vocadb", confidence=0.9, language="ja")
        self.assertEqual(LyricsDoc.from_dict(doc.to_dict()), doc)

    def test_lyrics_doc_flags(self):
        doc = LyricsDoc(lines=[LyricLine(1.0, "a", romaji="r")])
        self.assertTrue(doc.has_romaji)
        self.assertFalse(doc.has_translation)

    def test_job_states(self):
        self.assertTrue(JobState.DONE.finished)
        self.assertFalse(JobState.SYNCING.finished)
        self.assertEqual(Job(input="x").state, JobState.QUEUED)

    def test_normalize_text(self):
        self.assertEqual(normalize_text("【初音ミク】Senbonzakura (Official Video)!"), "senbonzakura")
        self.assertEqual(normalize_text("ＳＥＮＢＯＮ　ZAKURA"), "senbon zakura")

    def test_track_key_is_stable(self):
        self.assertEqual(track_key("Kurousa-P", "Senbonzakura"), track_key("kurousa p", "SENBONZAKURA [MV]"))
        self.assertNotEqual(track_key("a", "b"), track_key("a", "c"))


if __name__ == "__main__":
    unittest.main()
