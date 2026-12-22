import json
import shutil
import unittest
from pathlib import Path

from app.core.tagger import testpack
from app.core.tagger.common import TagError
from app.core.tagger.files import handler_for
from tests import fake_mutagen
from tests.helpers import TempHome
from tests.test_tagger import PNG, synced_doc


class FakeFfmpeg:

    def __init__(self):
        self.calls = []

    def __call__(self, args):
        self.calls.append(args)
        out = Path(args[-1])
        out.write_bytes(PNG if out.suffix == ".jpg" else b"\x00" * 32)
        if out.suffix == ".m4a":
            fake_mutagen.STORE_TAGS[str(out)] = {"tags": {}}


class VariantTest(unittest.TestCase):
    def test_plan_covers_formats_pictures_albums_and_containers(self):
        v = testpack.variants()
        self.assertEqual([x.num for x in v], list(range(1, 9)))
        self.assertEqual([x.fmt for x in v[:3]], ["compatible", "standard", "plain"])
        self.assertEqual({x.ext for x in v}, {"mp3", "m4a", "flac"})
        self.assertEqual(len({x.filename for x in v}), len(v))
        self.assertFalse(v[3].artist_picture)
        a, b = v[4], v[5]
        self.assertEqual((a.album, a.album_artist), (b.album, b.album_artist))
        self.assertNotEqual(a.artist, b.artist)
        self.assertEqual((a.track_no, b.track_no, a.track_total), (1, 2, 2))
        self.assertEqual(len({x.album for x in v if x.group != "B-album"}), len([x for x in v if x.group != "B-album"]))


class BuildPackTest(TempHome):
    def setUp(self):
        super().setUp()
        self._saved = fake_mutagen.install()
        self.run_ff = FakeFfmpeg()
        orig = self.run_ff.__call__

        def call(args):
            orig(args)
            out = Path(args[-1])
            if out.suffix == ".flac":
                fake_mutagen.STORE_TAGS[str(out)] = {"tags": fake_mutagen._VComment(), "pictures": []}

        self.call = call
        self.out = Path(self.home) / "pack"

    def tearDown(self):
        fake_mutagen.uninstall(self._saved)
        super().tearDown()

    def _build(self, **kw):
        real_copy = shutil.copyfile

        def copy(src, dst):
            real_copy(src, dst)
            if str(src) in fake_mutagen.STORE_TAGS:
                entry = fake_mutagen.STORE_TAGS[str(src)]
                fake_mutagen.STORE_TAGS[str(dst)] = {k: (type(v)() if not isinstance(v, list) else []) for k, v in entry.items()}
            return dst

        testpack.shutil.copyfile = copy
        try:
            return testpack.build_pack(self.out, synced_doc(), run=self.call, ffmpeg="ffmpeg", **kw)
        finally:
            testpack.shutil.copyfile = real_copy

    def test_builds_all_files_with_checklist_and_manifest(self):
        made = self._build()
        self.assertEqual([f.ok for f in made], [True] * 8, [f.problem for f in made])
        names = sorted(p.name for p in self.out.iterdir())
        self.assertIn("CHECKLIST.md", names)
        self.assertIn("pack.json", names)
        self.assertEqual(len([n for n in names if n.endswith((".mp3", ".m4a", ".flac"))]), 8)
        self.assertFalse((self.out / "_work").exists())
        manifest = json.loads((self.out / "pack.json").read_text(encoding="utf-8"))
        self.assertEqual(len(manifest), 8)
        self.assertEqual(manifest[0]["file"], made[0].path.name)

    def test_tags_follow_the_plan(self):
        made = self._build()
        got = {f.variant.num: handler_for(str(f.path)).read(str(f.path)) for f in made}
        self.assertEqual(got[1].lyrics_state, "synced")
        self.assertTrue(got[1].lyrics.startswith("[00:01.50]"))
        self.assertTrue(got[1].artist_picture)
        self.assertEqual(got[2].lyrics.splitlines()[0], "千本桜")
        self.assertTrue(got[2].synced)
        self.assertIsNone(got[3].synced)
        self.assertEqual(got[3].lyrics_state, "plain")
        self.assertIsNone(got[4].artist_picture)
        self.assertTrue(got[4].cover)
        self.assertEqual((got[5].album, got[6].album, got[5].album_artist, got[6].album_artist), (testpack.ALBUM,) * 2 + ("TAK",) * 2)
        self.assertEqual(got[6].artist, "TAK, DORIDORI")
        self.assertIsNone(got[7].artist_picture)
        self.assertTrue(got[8].artist_picture)

    def test_no_section_labels_in_any_file(self):
        for f in self._build():
            self.assertNotIn("Verse", handler_for(str(f.path)).read(str(f.path)).lyrics)

    def test_checklist_lists_every_file(self):
        made = self._build()
        text = (self.out / "CHECKLIST.md").read_text(encoding="utf-8")
        for f in made:
            self.assertIn(f"## {f.path.name}", text)
        self.assertIn("plain tone", text)

    def test_source_audio_is_used_instead_of_a_tone(self):
        src = Path(self.home) / "song.mp3"
        src.write_bytes(b"\x00" * 8)
        calls = []
        self.call = lambda a: (calls.append(a), FakeFfmpeg.__call__(self.run_ff, a), None)[2]
        self._build(source=src, seconds=45)
        first = next(c for c in calls if c[-1].endswith("base.mp3"))
        self.assertIn(str(src), first)
        self.assertIn("-t", first)
        self.assertIn("copy", first)
        self.assertFalse(any("sine" in " ".join(c) for c in calls if c[-1].endswith(("base.mp3", "base.m4a", "base.flac"))))

    def test_tone_is_used_without_a_source(self):
        calls = []
        self.call = lambda a: (calls.append(a), FakeFfmpeg.__call__(self.run_ff, a), None)[2]
        self._build()
        self.assertTrue(any("sine=frequency=440:duration=30" in a for c in calls for a in c))

    def test_errors(self):
        with self.assertRaisesRegex(TagError, "not found"):
            self._build(source=Path(self.home) / "missing.mp3")
        from app.core.models import LyricLine, LyricsDoc

        with self.assertRaisesRegex(TagError, "no timestamps"):
            testpack.build_pack(self.out, LyricsDoc([LyricLine(None, "a")], synced=False), run=self.call)


@unittest.skipUnless(shutil.which("ffmpeg") and __import__("importlib").util.find_spec("mutagen"), "needs ffmpeg and the real mutagen")
class RealPackTest(TempHome):
    def test_pack_on_real_files(self):
        made = testpack.build_pack(Path(self.home) / "pack", synced_doc())
        self.assertEqual([f.problem for f in made], [""] * 8)
        got = handler_for(str(made[0].path)).read(str(made[0].path))
        self.assertEqual((got.title, got.album_artist, got.lyrics_state), ("Utabako 01 compatible", "TAK", "synced"))
        self.assertGreater(got.duration, 25)
        self.assertEqual(got.cover.mime, "image/jpeg")


if __name__ == "__main__":
    unittest.main()
