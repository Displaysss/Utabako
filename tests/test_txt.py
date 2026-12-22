import json
import unittest
from pathlib import Path

from app.core.models import LyricLine, LyricsDoc
from app.core.tagger import embed, files, txt
from app.core.tagger.common import TagBundle, TagError
from tests import fake_mutagen
from tests.helpers import TempHome
from tests.test_tagger import synced_doc


class FilenameTest(unittest.TestCase):
    def test_normal_and_japanese(self):
        self.assertEqual(txt.txt_filename("TAK", "MTMTM"), "TAK - MTMTM.txt")
        self.assertEqual(txt.txt_filename("黒うさP", "千本桜"), "黒うさP - 千本桜.txt")

    def test_illegal_characters(self):
        self.assertEqual(txt.txt_filename("AC/DC", 'Who Made Who? <live> "x"'), "AC_DC - Who Made Who_ _live_ _x_.txt")

    def test_trailing_dots_spaces_and_whitespace(self):
        self.assertEqual(txt.txt_filename("A", "Title... "), "A - Title.txt")
        self.assertEqual(txt.txt_filename("  A  B ", "T"), "A B - T.txt")

    def test_missing_parts(self):
        self.assertEqual(txt.txt_filename(None, "T"), "T.txt")
        self.assertEqual(txt.txt_filename("A", ""), "A.txt")
        self.assertEqual(txt.txt_filename(None, None), "lyrics.txt")
        self.assertEqual(txt.txt_filename("???", "..."), "___.txt")

    def test_reserved_windows_names(self):
        self.assertEqual(txt.txt_filename(None, "CON"), "_CON.txt")
        self.assertEqual(txt.txt_filename(None, "nul"), "_nul.txt")
        self.assertEqual(txt.txt_filename(None, "Console"), "Console.txt")

    def test_long_names_are_capped_and_always_txt(self):
        name = txt.txt_filename("A" * 300, "B" * 300)
        self.assertLessEqual(len(name), txt.MAX_STEM + 4)
        self.assertTrue(name.endswith(".txt"))


class BuildTest(unittest.TestCase):
    def test_timestamped_with_header_and_no_labels(self):
        r = txt.build_txt(synced_doc(), "jp_romaji", title="T", artist="A", album="Al")
        self.assertEqual(r.text, "[ti:T]\n[ar:A]\n[al:Al]\n[00:01.50]千本桜\n[00:01.50]senbonzakura\n[00:04.00]\n"
                                 "[00:06.00]君の声\n[00:06.00]kimi no koe\n")
        self.assertNotIn("Verse", r.text)
        self.assertNotIn("Chorus", r.text)

    def test_header_from_the_document_when_names_are_not_given(self):
        self.assertTrue(txt.build_txt(synced_doc(), "jp").text.startswith("[ti:T]\n[ar:A]\n[00:01.50]"))

    def test_header_can_be_left_out(self):
        self.assertTrue(txt.build_txt(synced_doc(), "jp", title="T", header=False).text.startswith("[00:01.50]"))

    def test_body_equals_the_compatible_embedded_text(self):
        for mode in ("jp", "romaji", "jp_romaji", "en", "both"):
            doc = synced_doc()
            body = txt.build_txt(doc, mode, header=False).text.rstrip("\n")
            self.assertEqual(body, embed.build_payload(doc, mode, "compatible").text, mode)

    def test_unsynced_doc_is_plain_text_and_says_so(self):
        doc = LyricsDoc([LyricLine(None, "a", "r"), LyricLine(None, "b")], synced=False)
        r = txt.build_txt(doc, "jp_romaji", title="T")
        self.assertEqual(r.text, "a\nr\nb\n")
        self.assertIn("no timestamps", r.note)

    def test_mode_fallback_note_is_passed_on(self):
        doc = LyricsDoc([LyricLine(1.0, "a")], synced=True)
        self.assertIn("no romaji", txt.build_txt(doc, "romaji").note)


class WriteTest(TempHome):
    def test_written_into_lyrics_folder_as_utf8(self):
        path, _ = txt.write_txt(self.home, synced_doc(), "jp", title="千本桜", artist="黒うさP")
        self.assertEqual(path, Path(self.home) / "lyrics" / "黒うさP - 千本桜.txt")
        self.assertEqual(path.read_bytes().decode("utf-8").splitlines()[2], "[00:01.50]千本桜")
        self.assertNotIn(b"\r", path.read_bytes())

    def test_rewrite_replaces_and_leaves_no_temp_files(self):
        txt.write_txt(self.home, synced_doc(), "jp", title="T", artist="A")
        path, _ = txt.write_txt(self.home, synced_doc(), "romaji", title="T", artist="A")
        self.assertIn("senbonzakura", path.read_text(encoding="utf-8"))
        self.assertNotIn("千本桜", path.read_text(encoding="utf-8"))
        self.assertEqual([p.name for p in path.parent.iterdir()], ["A - T.txt"])

    def test_custom_folder_is_created(self):
        path, _ = txt.write_txt(self.home, synced_doc(), "jp", title="T", artist="A", folder=Path(self.home) / "x" / "y")
        self.assertEqual(path.parent, Path(self.home) / "x" / "y")
        self.assertTrue(path.is_file())

    def test_never_creates_an_lrc(self):
        txt.write_txt(self.home, synced_doc(), "jp", title="T", artist="A")
        self.assertEqual([p.suffix for p in Path(self.home).rglob("*") if p.is_file() and p.parent.name == "lyrics"], [".txt"])

    def test_unwritable_target_is_a_clear_error(self):
        blocker = Path(self.home) / "file"
        blocker.write_text("x")
        with self.assertRaises(TagError):
            txt.write_txt(self.home, synced_doc(), "jp", title="T", folder=blocker / "sub")


class EmbedFormatMatrixTest(TempHome):

    def setUp(self):
        super().setUp()
        self._saved = fake_mutagen.install()

    def tearDown(self):
        fake_mutagen.uninstall(self._saved)
        super().tearDown()

    def _file(self, ext):
        p = Path(self.home) / f"a.{ext}"
        p.write_bytes(b"\x00" * 8)
        if ext == "m4a":
            fake_mutagen.STORE_TAGS[str(p)] = {"tags": {}}
        elif ext == "flac":
            fake_mutagen.STORE_TAGS[str(p)] = {"tags": fake_mutagen._VComment(), "pictures": []}
        return p

    def test_matrix(self):
        for ext in ("mp3", "m4a", "flac"):
            for fmt in ("compatible", "standard", "plain"):
                with self.subTest(ext=ext, fmt=fmt):
                    p = self._file(ext)
                    h = files.handler_for(str(p))
                    pl = embed.build_payload(synced_doc(), "jp_romaji", fmt)
                    h.write(p, TagBundle(lyrics=pl.text, lyrics_lang=pl.lang, synced=(pl.synced or []) if h.synced_lyrics else None))
                    got = h.read(p)
                    self.assertEqual(got.lyrics, pl.text)
                    self.assertEqual(got.lyrics.startswith("[00:01.50]"), fmt == "compatible")
                    self.assertEqual(bool(got.synced), ext == "mp3" and fmt != "plain")
                    if fmt == "compatible":
                        self.assertEqual(got.lyrics, txt.build_txt(synced_doc(), "jp_romaji", header=False).text.rstrip("\n"))

    def test_switching_to_plain_on_mp3_removes_old_sylt(self):
        p = self._file("mp3")
        h = files.handler_for(str(p))
        for fmt in ("compatible", "plain"):
            pl = embed.build_payload(synced_doc(), "jp", fmt)
            h.write(p, TagBundle(lyrics=pl.text, synced=pl.synced or []))
        self.assertIsNone(h.read(p).synced)


if __name__ == "__main__":
    unittest.main()
