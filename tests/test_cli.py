import contextlib
import io
import json
import unittest

from app.cli.main import main
from pathlib import Path

from tests.helpers import TempHome

FIXTURES = Path(__file__).parent / "fixtures"


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(list(argv))
    return code, out.getvalue(), err.getvalue()


class CliTest(TempHome):
    def test_info(self):
        code, out, _ = run("info")
        self.assertEqual(code, 0)
        self.assertIn(self.home, out)

    def test_doctor_runs(self):
        code, out, _ = run("doctor")
        self.assertEqual(code, 0)
        self.assertIn("Python", out)

    def test_settings_set_and_show(self):
        self.assertEqual(run("settings", "set", "theme", "light")[0], 0)
        _, out, _ = run("settings", "show")
        self.assertEqual(json.loads(out)["theme"], "light")

    def test_settings_invalid_value(self):
        code, _, err = run("settings", "set", "theme", "neon")
        self.assertEqual(code, 2)
        self.assertIn("theme must be one of", err)

    def test_settings_reset(self):
        run("settings", "set", "theme", "light")
        run("settings", "reset")
        _, out, _ = run("settings", "show")
        self.assertEqual(json.loads(out)["theme"], "dark")

    def test_cache_stats_and_clear(self):
        self.assertEqual(run("cache", "stats")[0], 0)
        self.assertEqual(run("cache", "clear")[0], 0)

    def test_wiki_replay_search_and_show(self):
        replay = str(FIXTURES / "wiki_replay")
        base = ["wiki", "search", "--title", "Test Song", "--artist", "Test Producer", "--replay", replay]
        code, out, _ = run(*base)
        self.assertEqual(code, 0)
        self.assertIn("1. ok", out)
        self.assertIn("Test Song/Test Producer", out)
        code, out, err = run(*[*base[:1], "show", *base[2:], "--mode", "both"])
        self.assertEqual(code, 0)
        self.assertIn("テスト行その一\nTesuto gyō sono ichi\nTest line one", out)
        self.assertIn("modes available: jp, romaji, jp_romaji, en, both", err)

    def test_wiki_replay_unrecorded_query_is_an_error(self):
        code, _, err = run("wiki", "search", "--title", "Unknown Thing", "--replay", str(FIXTURES / "wiki_replay"))
        self.assertEqual(code, 1)
        self.assertIn("404", err)

    def test_wiki_nothing_found_message_and_show_fails(self):
        folder = Path(self.home) / "rec"
        folder.mkdir()
        params = {"action": "query", "list": "prefixsearch", "pssearch": "Nothing", "pslimit": 10, "format": "json"}
        params2 = {"action": "query", "list": "search", "srsearch": "Nothing", "srlimit": 10, "srwhat": "title",
                   "format": "json"}
        for n, pr, body in ((1, params, {"query": {"prefixsearch": []}}), (2, params2, {"query": {"search": []}})):
            rec = {"method": "GET", "url": "https://vocaloidlyrics.miraheze.org/w/api.php", "params": pr,
                   "status": 200, "text": json.dumps(body)}
            (folder / f"{n:03d}.json").write_text(json.dumps(rec), encoding="utf-8")
        code, out, _ = run("wiki", "search", "--title", "Nothing", "--replay", str(folder))
        self.assertEqual(code, 0)
        self.assertIn("no lyrics found", out)
        self.assertEqual(run("wiki", "show", "--title", "Nothing", "--replay", str(folder))[0], 1)

    def test_wiki_replay_empty_folder_is_an_error(self):
        code, _, err = run("wiki", "search", "--title", "x", "--replay", self.home)
        self.assertEqual(code, 1)
        self.assertIn("no recorded responses", err)

    def test_vocadb_replay_search_and_show(self):
        base = ["--title", "Test Song", "--artist", "Test Producer", "--replay", str(FIXTURES / "vocadb_replay")]
        code, out, _ = run("vocadb", "search", *base)
        self.assertEqual(code, 0)
        self.assertIn("1. ok", out)
        self.assertIn("producers: Test Producer, Test P, テストP", out)
        code, out, err = run("vocadb", "show", *base, "--mode", "both")
        self.assertEqual(code, 0)
        self.assertIn("modes available: jp, romaji, jp_romaji, en, both", err)
        self.assertIn("テスト一行目\ntesuto ichigyoume\nTest line one", out)

    def test_lyrics_resolver_replay_all_three_providers(self):
        import shutil
        folder = Path(self.home) / "all_replay"
        folder.mkdir()
        n = 0
        for sub in ("wiki_replay", "vocadb_replay", "lrclib_replay"):
            for f in sorted((FIXTURES / sub).glob("*.json")):
                n += 1
                shutil.copy(f, folder / f"{n:03d}.json")
        code, out, err = run("lyrics", "Test Producer - Test Song", "--duration", "252", "--replay", str(folder), "--no-romaji")
        self.assertEqual(code, 0)
        self.assertIn("vocadb: identified", err)
        self.assertIn("lrclib: Test Song", err)
        self.assertIn("result: 4 lines, synced", err)
        self.assertIn("[00:12.40]Test line one", out)
        self.assertIn("[ar:Test Producer]", out)

    def test_tags_write_and_show_mp3(self):
        from tests import fake_mutagen
        from app.core.models import LyricLine, LyricsDoc

        saved = fake_mutagen.install()
        try:
            mp3 = Path(self.home) / "a.mp3"
            mp3.write_bytes(b"\x00" * 8)
            cover = Path(self.home) / "c.png"
            cover.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 10)
            doc = LyricsDoc([LyricLine(0.0, "[Verse 1]"), LyricLine(1.0, "千本桜", "senbonzakura")], synced=True, language="ja")
            js = Path(self.home) / "d.json"
            js.write_text(json.dumps(doc.to_dict(), ensure_ascii=False), encoding="utf-8")
            code, _, err = run("tags", "write", str(mp3), "--title", "T", "--artist", "A", "--year", "2025", "--cover", str(cover),
                               "--doc", str(js), "--mode", "jp_romaji", "--format", "compatible")
            self.assertEqual(code, 0)
            self.assertIn("compatible format", err)
            self.assertIn("SYLT 2 lines", err)
            code, out, _ = run("tags", "show", str(mp3), "--lyrics-text")
            self.assertEqual(code, 0)
            self.assertIn("title:        T", out)
            self.assertIn("image/png", out)
            self.assertIn("lyrics:       synced", out)
            self.assertIn("[00:01.00]千本桜", out)
            self.assertNotIn("Verse", out)
        finally:
            fake_mutagen.uninstall(saved)

    def test_tags_write_album_artist_defaults_to_first_credited_artist(self):
        from tests import fake_mutagen

        saved = fake_mutagen.install()
        try:
            f = Path(self.home) / "b.mp3"
            f.write_bytes(b"\x00" * 8)
            code, _, _ = run("tags", "write", str(f), "--title", "T", "--artist", "TAK, DORIDORI", "--album", "Al")
            self.assertEqual(code, 0)
            _, out, _ = run("tags", "show", str(f))
            self.assertIn("album artist: TAK", out)
            run("tags", "write", str(f), "--album-artist", "Other")
            _, out, _ = run("tags", "show", str(f))
            self.assertIn("album artist: Other", out)
        finally:
            fake_mutagen.uninstall(saved)

    def test_tags_write_m4a_and_flac_report_what_the_format_cannot_hold(self):
        from tests import fake_mutagen
        from app.core.models import LyricLine, LyricsDoc

        saved = fake_mutagen.install()
        try:
            doc = LyricsDoc([LyricLine(1.0, "千本桜", "senbonzakura")], synced=True, language="ja")
            js = Path(self.home) / "d.json"
            js.write_text(json.dumps(doc.to_dict(), ensure_ascii=False), encoding="utf-8")
            pic = Path(self.home) / "c.png"
            pic.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 10)
            for ext, entry in (("m4a", {"tags": {}}), ("flac", {"tags": fake_mutagen._VComment(), "pictures": []})):
                f = Path(self.home) / f"a.{ext}"
                f.write_bytes(b"\x00" * 8)
                fake_mutagen.STORE_TAGS[str(f)] = entry
                code, _, err = run("tags", "write", str(f), "--title", "T", "--artist-picture", str(pic), "--doc", str(js),
                                   "--mode", "jp_romaji", "--format", "compatible")
                self.assertEqual(code, 0, err)
                self.assertIn("no synced-lyrics tag", err)
                self.assertIn("no SYLT", err)
                self.assertEqual("no artist-picture slot" in err, ext == "m4a")
                code, out, _ = run("tags", "show", str(f), "--lyrics-text")
                self.assertEqual(code, 0)
                self.assertIn("title:        T", out)
                self.assertIn("lyrics:       lrc", out)
                self.assertIn("[00:01.00]千本桜", out)
                self.assertIn("synced (SYLT): - (not available in", out)
        finally:
            fake_mutagen.uninstall(saved)

    def test_tags_write_with_txt(self):
        from tests import fake_mutagen
        from app.core.models import LyricLine, LyricsDoc

        saved = fake_mutagen.install()
        try:
            f = Path(self.home) / "a.m4a"
            f.write_bytes(b"\x00" * 8)
            fake_mutagen.STORE_TAGS[str(f)] = {"tags": {}}
            doc = LyricsDoc([LyricLine(0.0, "[Verse 1]"), LyricLine(1.0, "千本桜", "senbonzakura")], synced=True, language="ja")
            js = Path(self.home) / "d.json"
            js.write_text(json.dumps(doc.to_dict(), ensure_ascii=False), encoding="utf-8")
            run("settings", "set", "output_dir", str(Path(self.home) / "music"))
            code, _, err = run("tags", "write", str(f), "--title", "千本桜", "--artist", "黒うさP", "--doc", str(js), "--txt")
            self.assertEqual(code, 0, err)
            self.assertTrue((Path(self.home) / "music" / "lyrics" / "黒うさP - 千本桜.txt").is_file())
            import re
            m = re.search(r"\.txt written to (.+?\.txt)", err)
            self.assertIsNotNone(m, err)
            written = Path(m.group(1))
            self.assertEqual(written.name, "黒うさP - 千本桜.txt")
            self.assertEqual(written.read_text(encoding="utf-8"),
                             "[ti:千本桜]\n[ar:黒うさP]\n[00:01.00]千本桜\n[00:01.00]senbonzakura\n")
            custom = Path(self.home) / "out"
            code, _, err = run("tags", "write", str(f), "--doc", str(js), "--txt-dir", str(custom))
            self.assertEqual(code, 0, err)
            self.assertTrue((custom / "黒うさP - 千本桜.txt").is_file())
            code, _, err = run("tags", "write", str(f), "--txt")
            self.assertEqual(code, 1)
            self.assertIn("--txt needs --doc", err)
        finally:
            fake_mutagen.uninstall(saved)

    def test_tags_unsupported_extension_and_missing_file(self):
        code, _, err = run("tags", "show", "song.ogg")
        self.assertEqual(code, 1)
        self.assertIn("not supported", err)

    def test_lyrics_needs_a_title(self):
        self.assertEqual(run("lyrics")[0], 2)

    def test_romaji_without_pykakasi_is_a_clear_error(self):
        import sys
        saved = sys.modules.get("pykakasi")
        sys.modules["pykakasi"] = None
        try:
            code, _, err = run("romaji", "千本桜")
        finally:
            if saved is None:
                sys.modules.pop("pykakasi", None)
            else:
                sys.modules["pykakasi"] = saved
        self.assertEqual(code, 1)
        self.assertIn("pykakasi is not installed", err)

    def test_wiki_bad_pick(self):
        code, _, _ = run("wiki", "show", "--title", "Test Song", "--artist", "Test Producer", "--pick", "5",
                         "--replay", str(FIXTURES / "wiki_replay"))
        self.assertEqual(code, 2)

    def test_lrclib_replay_search_and_show(self):
        base = ["lrclib", "search", "--title", "Test Song", "--artist", "Test Producer feat. Hatsune Miku",
                "--duration", "252", "--replay", str(FIXTURES / "lrclib_replay")]
        code, out, _ = run(*base)
        self.assertEqual(code, 0)
        self.assertIn("1. ok", out)
        self.assertIn("synced", out)
        self.assertIn("SKIP", out)
        code, out, err = run(*["lrclib", "show", *base[2:]])
        self.assertEqual(code, 0)
        self.assertIn("[00:12.40]Test line one", out)
        self.assertIn("[00:21.00]\n", out)
        self.assertIn("4 lines, synced", err)
        code, out, _ = run(*["lrclib", "show", *base[2:], "--plain"])
        self.assertIn("\nTest line one\nTest line two\n", out)
        self.assertNotIn("[00:12.40]", out)

    def test_lrclib_show_second_result_is_plain_text(self):
        code, out, err = run("lrclib", "show", "--title", "Test Song", "--artist", "Test Producer feat. Hatsune Miku",
                             "--duration", "252", "--pick", "2", "--replay", str(FIXTURES / "lrclib_replay"))
        self.assertEqual(code, 0)
        self.assertIn("plain (no timestamps)", err)


if __name__ == "__main__":
    unittest.main()
