import sys
import unittest
from pathlib import Path

from app.core.lyrics import lrc
from app.core.models import LyricLine, LyricsDoc
from app.core.tagger import embed, mp3
from app.core.tagger.common import Picture, TagBundle, TagError
from tests import fake_mutagen
from tests.helpers import TempHome

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 20
JPG = b"\xff\xd8\xff" + b"y" * 20


def synced_doc():
    return LyricsDoc(
        [LyricLine(0.0, "[Verse 1]"), LyricLine(1.5, "千本桜", "senbonzakura", "Thousand cherry trees"), LyricLine(4.0, ""),
         LyricLine(4.25, "[Chorus]"), LyricLine(6.0, "君の声", "kimi no koe", "Your voice")],
        synced=True, source="lrclib", language="ja", tags={"ti": "T", "ar": "A"})


class PayloadTest(unittest.TestCase):
    def test_compatible_has_lrc_text_and_sylt(self):
        p = embed.build_payload(synced_doc(), "jp_romaji", "compatible")
        self.assertEqual(p.text, "[00:01.50]千本桜\n[00:01.50]senbonzakura\n[00:04.00]\n[00:06.00]君の声\n[00:06.00]kimi no koe")
        self.assertEqual(p.synced, [("千本桜", 1500), ("senbonzakura", 1500), ("君の声", 6000), ("kimi no koe", 6000)])
        self.assertEqual(p.lang, "jpn")

    def test_standard_has_plain_text_and_sylt(self):
        p = embed.build_payload(synced_doc(), "jp", "standard")
        self.assertEqual(p.text, "千本桜\n\n君の声")
        self.assertEqual(p.synced, [("千本桜", 1500), ("君の声", 6000)])

    def test_plain_has_no_sylt(self):
        p = embed.build_payload(synced_doc(), "both", "plain")
        self.assertIsNone(p.synced)
        self.assertEqual(p.text, "千本桜\nsenbonzakura\nThousand cherry trees\n\n君の声\nkimi no koe\nYour voice")

    def test_section_labels_never_reach_the_tags(self):
        for fmt in ("compatible", "standard", "plain"):
            p = embed.build_payload(synced_doc(), "both", fmt)
            self.assertNotIn("Verse", p.text)
            self.assertNotIn("Chorus", p.text)
            self.assertFalse(any("Verse" in t or "Chorus" in t for t, _ in (p.synced or [])))

    def test_unsynced_doc_is_plain_text_without_sylt_and_says_so(self):
        doc = LyricsDoc([LyricLine(None, "a", "r"), LyricLine(None, "b")], synced=False, language="en")
        p = embed.build_payload(doc, "jp_romaji", "compatible")
        self.assertEqual((p.text, p.synced, p.lang), ("a\nr\nb", None, "eng"))
        self.assertIn("no timestamps", p.note)

    def test_missing_layer_falls_back_with_a_note(self):
        doc = LyricsDoc([LyricLine(1.0, "a")], synced=True)
        p = embed.build_payload(doc, "romaji", "standard")
        self.assertEqual(p.text, "a")
        self.assertIn("no romaji", p.note)

    def test_unknown_format(self):
        with self.assertRaises(ValueError):
            embed.build_payload(synced_doc(), "jp", "fancy")


class Mp3Test(TempHome):
    def setUp(self):
        super().setUp()
        self._saved = fake_mutagen.install()
        self.path = Path(self.home) / "a.mp3"
        self.path.write_bytes(b"\x00" * 16)

    def tearDown(self):
        fake_mutagen.uninstall(self._saved)
        super().tearDown()

    def test_roundtrip_all_fields(self):
        payload = embed.build_payload(synced_doc(), "jp_romaji", "compatible")
        bundle = TagBundle(title="MTMTM", artist="TAK, DORIDORI", album_artist="TAK", album="MTMTM - Single", track_no=1, track_total=3,
                           year=2025, cover=Picture(JPG, "image/jpeg"), artist_picture=Picture(PNG, "image/png"),
                           lyrics=payload.text, lyrics_lang=payload.lang, synced=payload.synced)
        mp3.write_mp3(self.path, bundle)
        got = mp3.read_mp3(self.path)
        self.assertEqual((got.title, got.artist, got.album_artist, got.album), ("MTMTM", "TAK, DORIDORI", "TAK", "MTMTM - Single"))
        self.assertEqual((got.track_no, got.track_total, got.year), (1, 3, 2025))
        self.assertEqual(got.cover, Picture(JPG, "image/jpeg"))
        self.assertEqual(got.artist_picture, Picture(PNG, "image/png"))
        self.assertEqual(got.lyrics, payload.text)
        self.assertEqual(got.synced, payload.synced)
        self.assertEqual((got.lyrics_lang, got.container, got.lyrics_state), ("jpn", "ID3v2.3", "synced"))
        self.assertEqual(got.duration, 213.5)

    def test_saved_as_id3v23_with_utf16_and_year_as_tyer(self):
        mp3.write_mp3(self.path, TagBundle(title="千本桜", year=2011))
        stored = fake_mutagen.STORE[str(self.path)]
        self.assertEqual(stored["version"], (2, 3, 0))
        ids = {f.FrameID: f for f in stored["frames"]}
        self.assertEqual(ids["TIT2"].encoding, 1)
        self.assertIn("TYER", ids)
        self.assertNotIn("TDRC", ids)

    def test_none_leaves_fields_alone_and_empty_removes(self):
        mp3.write_mp3(self.path, TagBundle(title="T", artist="A", album="Al", lyrics="x", synced=[("x", 1)]))
        mp3.write_mp3(self.path, TagBundle(title="T2", album="", lyrics="", synced=[]))
        got = mp3.read_mp3(self.path)
        self.assertEqual((got.title, got.artist, got.album, got.lyrics, got.synced), ("T2", "A", None, None, None))
        self.assertEqual(got.lyrics_state, "none")

    def test_unmanaged_frames_survive(self):
        fake_mutagen.STORE[str(self.path)] = {"frames": [fake_mutagen.TSSE(encoding=3, text=["Lavf"])], "version": (2, 3, 0)}
        mp3.write_mp3(self.path, TagBundle(title="T"))
        self.assertIn("TSSE", [f.FrameID for f in fake_mutagen.STORE[str(self.path)]["frames"]])

    def test_cover_and_artist_picture_replace_only_their_own_type(self):
        mp3.write_mp3(self.path, TagBundle(cover=Picture(JPG), artist_picture=Picture(PNG, "image/png")))
        mp3.write_mp3(self.path, TagBundle(cover=Picture(JPG + b"2")))
        got = mp3.read_mp3(self.path)
        self.assertEqual(got.cover.data, JPG + b"2")
        self.assertEqual(got.artist_picture.data, PNG)

    def test_rewriting_lyrics_does_not_duplicate(self):
        for text in ("one", "two"):
            mp3.write_mp3(self.path, TagBundle(lyrics=text, lyrics_lang="eng"))
        frames = [f for f in fake_mutagen.STORE[str(self.path)]["frames"] if f.FrameID == "USLT"]
        self.assertEqual([f.text for f in frames], ["two"])

    def test_lyrics_state(self):
        mp3.write_mp3(self.path, TagBundle(lyrics="[00:01.00]a"))
        self.assertEqual(mp3.read_mp3(self.path).lyrics_state, "lrc")
        mp3.write_mp3(self.path, TagBundle(lyrics="a\nb"))
        self.assertEqual(mp3.read_mp3(self.path).lyrics_state, "plain")

    def test_file_without_tag_reads_empty(self):
        got = mp3.read_mp3(self.path)
        self.assertEqual((got.title, got.lyrics_state), (None, "none"))

    def test_missing_file_is_a_clear_error(self):
        with self.assertRaises(TagError):
            mp3.write_mp3(Path(self.home) / "nope.mp3", TagBundle(title="x"))
        with self.assertRaises(TagError):
            mp3.read_mp3(Path(self.home) / "nope.mp3")

    def test_without_mutagen_is_a_clear_error(self):
        fake_mutagen.uninstall(self._saved)
        saved = {k: sys.modules.get(k) for k in ("mutagen", "mutagen.id3")}
        sys.modules["mutagen"] = None
        sys.modules["mutagen.id3"] = None
        try:
            with self.assertRaisesRegex(TagError, "pip install mutagen"):
                mp3.read_mp3(self.path)
        finally:
            for k, v in saved.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v
            self._saved = fake_mutagen.install()


if __name__ == "__main__":
    unittest.main()
