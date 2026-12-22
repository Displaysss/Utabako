import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from app.core.tagger import embed, files, flac, m4a
from app.core.tagger.common import Picture, TagBundle, TagError
from app.core.models import LyricLine, LyricsDoc
from tests import fake_mutagen
from tests.helpers import TempHome

PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + (10).to_bytes(4, "big") + (20).to_bytes(4, "big") + b"x" * 10
JPG = b"\xff\xd8\xff\xe0\x00\x04ab\xff\xc0\x00\x0b\x08\x00\x30\x00\x40\x01" + b"y" * 10


def full_bundle(**kw):
    doc = LyricsDoc([LyricLine(0.0, "[Verse 1]"), LyricLine(1.5, "千本桜", "senbonzakura"), LyricLine(6.0, "君の声", "kimi no koe")],
                    synced=True, language="ja")
    payload = embed.build_payload(doc, "jp_romaji", "compatible")
    base = dict(title="MTMTM", artist="TAK, DORIDORI", album_artist="TAK", album="MTMTM - Single", track_no=1, track_total=3,
                year=2025, cover=Picture(JPG, "image/jpeg"), artist_picture=Picture(PNG, "image/png"),
                lyrics=payload.text, lyrics_lang=payload.lang, synced=payload.synced)
    base.update(kw)
    return TagBundle(**base), payload


class _Base:

    ext = ""
    has_artist_picture = False

    def make_file(self, path: Path):
        raise NotImplementedError

    def setUp(self):
        super().setUp()
        self.path = Path(self.home) / f"a.{self.ext}"
        self.make_file(self.path)
        self.h = files.handler_for(str(self.path))

    def test_roundtrip_all_fields(self):
        bundle, payload = full_bundle()
        self.h.write(self.path, bundle)
        got = self.h.read(self.path)
        self.assertEqual((got.title, got.artist, got.album_artist, got.album), ("MTMTM", "TAK, DORIDORI", "TAK", "MTMTM - Single"))
        self.assertEqual((got.track_no, got.track_total, got.year), (1, 3, 2025))
        self.assertEqual(got.cover.data, JPG)
        self.assertEqual(got.cover.mime, "image/jpeg")
        self.assertEqual(got.lyrics, payload.text)
        self.assertEqual(got.lyrics_state, "lrc")
        self.assertIsNone(got.synced)
        self.assertTrue(got.duration)
        if self.has_artist_picture:
            self.assertEqual(got.artist_picture, Picture(PNG, "image/png"))
        else:
            self.assertIsNone(got.artist_picture)

    def test_none_leaves_fields_alone_and_empty_removes(self):
        self.h.write(self.path, TagBundle(title="T", artist="A", album="Al", year=2020, track_no=2, track_total=5, lyrics="x"))
        self.h.write(self.path, TagBundle(title="T2", album="", year=0, track_no=0, lyrics=""))
        got = self.h.read(self.path)
        self.assertEqual((got.title, got.artist, got.album, got.year, got.track_no, got.track_total, got.lyrics),
                         ("T2", "A", None, None, None, None, None))
        self.assertEqual(got.lyrics_state, "none")

    def test_track_without_total(self):
        self.h.write(self.path, TagBundle(track_no=4, track_total=9))
        self.h.write(self.path, TagBundle(track_no=7))
        got = self.h.read(self.path)
        self.assertEqual((got.track_no, got.track_total), (7, None))

    def test_png_cover_keeps_its_type(self):
        self.h.write(self.path, TagBundle(cover=Picture(PNG, "image/png")))
        got = self.h.read(self.path)
        self.assertEqual((got.cover.mime, got.cover.data), ("image/png", PNG))

    def test_removing_the_cover(self):
        self.h.write(self.path, TagBundle(cover=Picture(JPG)))
        self.h.write(self.path, TagBundle(cover=Picture(b"")))
        self.assertIsNone(self.h.read(self.path).cover)

    def test_rewriting_lyrics_replaces(self):
        for text in ("one", "two"):
            self.h.write(self.path, TagBundle(lyrics=text))
        self.assertEqual(self.h.read(self.path).lyrics, "two")

    def test_synced_in_the_bundle_is_ignored(self):
        self.h.write(self.path, TagBundle(title="T", lyrics="a", synced=[("a", 1000)]))
        self.assertIsNone(self.h.read(self.path).synced)

    def test_file_without_tags_reads_empty(self):
        got = self.h.read(self.path)
        self.assertEqual((got.title, got.lyrics_state), (None, "none"))

    def test_missing_file_is_a_clear_error(self):
        with self.assertRaises(TagError):
            self.h.write(Path(self.home) / f"nope.{self.ext}", TagBundle(title="x"))
        with self.assertRaises(TagError):
            self.h.read(Path(self.home) / f"nope.{self.ext}")

    def test_not_this_format_is_a_clear_error(self):
        bad = Path(self.home) / f"bad.{self.ext}"
        bad.write_bytes(b"not audio at all" * 4)
        with self.assertRaises(TagError):
            self.h.read(bad)
        with self.assertRaises(TagError):
            self.h.write(bad, TagBundle(title="x"))

    def test_section_labels_never_reach_the_file(self):
        _, payload = full_bundle()
        self.h.write(self.path, TagBundle(lyrics=payload.text))
        self.assertNotIn("Verse", self.h.read(self.path).lyrics)


class FakeMixin:
    def setUp(self):
        self._saved = fake_mutagen.install()
        super().setUp()

    def tearDown(self):
        fake_mutagen.uninstall(self._saved)
        super().tearDown()


class M4aFakeTest(FakeMixin, _Base, TempHome):
    ext = "m4a"

    def make_file(self, path):
        path.write_bytes(b"\x00" * 16)
        fake_mutagen.STORE_TAGS[str(path)] = {"tags": {}}

    def test_not_this_format_is_a_clear_error(self):
        pass

    def test_atoms_used(self):
        bundle, _ = full_bundle()
        self.h.write(self.path, bundle)
        tags = fake_mutagen.STORE_TAGS[str(self.path)]["tags"]
        self.assertEqual(tags["\xa9nam"], ["MTMTM"])
        self.assertEqual(tags["trkn"], [(1, 3)])
        self.assertEqual(tags["\xa9day"], ["2025"])
        self.assertEqual(tags["covr"][0].imageformat, 13)
        self.assertEqual(sorted(k for k in tags if k.startswith(("\xa9", "a", "t", "c"))),
                         sorted(["\xa9nam", "\xa9ART", "aART", "\xa9alb", "trkn", "\xa9day", "covr", "\xa9lyr"]))

    def test_unmanaged_atoms_survive(self):
        fake_mutagen.STORE_TAGS[str(self.path)]["tags"]["\xa9too"] = ["Lavf"]
        self.h.write(self.path, TagBundle(title="T"))
        self.assertEqual(fake_mutagen.STORE_TAGS[str(self.path)]["tags"]["\xa9too"], ["Lavf"])


class FlacFakeTest(FakeMixin, _Base, TempHome):
    ext = "flac"
    has_artist_picture = True

    def make_file(self, path):
        path.write_bytes(b"\x00" * 16)
        fake_mutagen.STORE_TAGS[str(path)] = {"tags": fake_mutagen._VComment(), "pictures": []}

    def test_not_this_format_is_a_clear_error(self):
        pass

    def test_fields_used_and_picture_types(self):
        bundle, _ = full_bundle()
        self.h.write(self.path, bundle)
        entry = fake_mutagen.STORE_TAGS[str(self.path)]
        self.assertEqual(entry["tags"]["TRACKNUMBER"], ["1"])
        self.assertEqual(entry["tags"]["TRACKTOTAL"], ["3"])
        self.assertEqual(entry["tags"]["DATE"], ["2025"])
        self.assertEqual(sorted((p.type, p.mime) for p in entry["pictures"]), [(3, "image/jpeg"), (8, "image/png")])
        cover = next(p for p in entry["pictures"] if p.type == 3)
        self.assertEqual((cover.width, cover.height), (64, 48))

    def test_cover_and_artist_picture_replace_only_their_own_type(self):
        self.h.write(self.path, TagBundle(cover=Picture(JPG), artist_picture=Picture(PNG, "image/png")))
        self.h.write(self.path, TagBundle(cover=Picture(JPG + b"2")))
        got = self.h.read(self.path)
        self.assertEqual(got.cover.data, JPG + b"2")
        self.assertEqual(got.artist_picture.data, PNG)

    def test_reads_track_written_as_n_of_total_and_alternative_names(self):
        fake_mutagen.STORE_TAGS[str(self.path)]["tags"].update({"tracknumber": ["2/9"], "UNSYNCEDLYRICS": ["x"], "year": ["2011-05-01"]})
        got = self.h.read(self.path)
        self.assertEqual((got.track_no, got.track_total, got.lyrics, got.year), (2, 9, "x", 2011))

    def test_comment_names_are_case_insensitive_on_write(self):
        fake_mutagen.STORE_TAGS[str(self.path)]["tags"]["title"] = ["old"]
        self.h.write(self.path, TagBundle(title="new"))
        self.assertEqual(self.h.read(self.path).title, "new")
        self.assertEqual(len(fake_mutagen.STORE_TAGS[str(self.path)]["tags"]), 1)


class ImageSizeTest(unittest.TestCase):
    def test_png_jpeg_and_unknown(self):
        self.assertEqual(flac.image_size(PNG), (10, 20))
        self.assertEqual(flac.image_size(JPG), (64, 48))
        self.assertEqual(flac.image_size(b"junk"), (0, 0))
        self.assertEqual(flac.image_size(b""), (0, 0))


class HandlerTest(unittest.TestCase):
    def test_by_extension(self):
        self.assertEqual(files.handler_for("a.MP3").name, "MP3")
        self.assertEqual(files.handler_for("a.m4a").name, "M4A")
        self.assertEqual(files.handler_for("dir.x/a.flac").name, "FLAC")
        h = files.handler_for("a.m4a")
        self.assertEqual((h.synced_lyrics, h.artist_picture), (False, False))
        self.assertEqual((files.handler_for("a.mp3").synced_lyrics, files.handler_for("a.flac").artist_picture), (True, True))

    def test_unsupported(self):
        for name in ("a.ogg", "a", "a.wav"):
            with self.assertRaises(TagError):
                files.handler_for(name)

    def test_without_mutagen_is_a_clear_error(self):
        saved = {k: sys.modules.get(k) for k in ("mutagen", "mutagen.mp4", "mutagen.flac")}
        for k in saved:
            sys.modules[k] = None
        try:
            for name, mod in (("a.m4a", m4a), ("a.flac", flac)):
                with self.assertRaisesRegex(TagError, "pip install mutagen"):
                    files.handler_for(name).read(name)
        finally:
            for k, v in saved.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v


def _real_mutagen() -> bool:
    try:
        import mutagen.flac
        import mutagen.mp4
        return True
    except ImportError:
        return False


@unittest.skipUnless(shutil.which("ffmpeg") and _real_mutagen(), "needs ffmpeg and the real mutagen")
class RealFilesMixin:

    def make_file(self, path):
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", str(path)],
                       check=True)

    def test_keeps_the_encoder_tag(self):
        self.h.write(self.path, TagBundle(title="T"))
        self.assertEqual(self.h.read(self.path).title, "T")
        self.assertGreater(self.h.read(self.path).duration, 0.5)

    def test_real_file_survives_a_second_write(self):
        bundle, payload = full_bundle()
        self.h.write(self.path, bundle)
        self.h.write(self.path, TagBundle(lyrics="new"))
        got = self.h.read(self.path)
        self.assertEqual((got.title, got.lyrics, got.cover.data), ("MTMTM", "new", JPG))


class M4aRealTest(RealFilesMixin, _Base, TempHome):
    ext = "m4a"


class FlacRealTest(RealFilesMixin, _Base, TempHome):
    ext = "flac"
    has_artist_picture = True


if __name__ == "__main__":
    unittest.main()
