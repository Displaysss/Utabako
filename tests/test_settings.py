import json
import unittest
from pathlib import Path

from app.core import paths, settings as S
from tests.helpers import TempHome


class SettingsTest(TempHome):
    def test_defaults(self):
        s = S.Settings()
        self.assertEqual((s.theme, s.audio_format, s.embed_format), ("dark", "mp3", "compatible"))
        self.assertTrue(s.prefer_topic)

    def test_load_missing_file_gives_defaults(self):
        self.assertEqual(S.load(), S.Settings())

    def test_roundtrip(self):
        s = S.Settings(theme="light", whisper_model="small", auto_sync=False)
        S.save(s)
        self.assertEqual(S.load(), s)

    def test_coerce_choice_is_case_insensitive(self):
        self.assertEqual(S.Settings.coerce("theme", "DARK"), "dark")
        self.assertEqual(S.Settings.coerce("log_level", "debug"), "DEBUG")

    def test_coerce_rejects_bad_choice(self):
        with self.assertRaises(S.SettingsError):
            S.Settings.coerce("theme", "purple")

    def test_coerce_bool_words(self):
        self.assertTrue(S.Settings.coerce("auto_sync", "yes"))
        self.assertFalse(S.Settings.coerce("auto_sync", "off"))
        with self.assertRaises(S.SettingsError):
            S.Settings.coerce("auto_sync", "maybe")

    def test_unknown_key_rejected(self):
        with self.assertRaises(S.SettingsError):
            S.Settings.coerce("nope", "1")
        with self.assertRaises(S.SettingsError):
            S.Settings.coerce("schema_version", "2")

    def test_from_dict_drops_unknown_and_fixes_bad_values(self):
        s = S.Settings.from_dict({"theme": "neon", "audio_format": "m4a", "junk": 1})
        self.assertEqual(s.theme, "dark")
        self.assertEqual(s.audio_format, "m4a")

    def test_migration_from_v0(self):
        path = paths.settings_path()
        path.write_text(json.dumps({"theme": "light"}), encoding="utf-8")
        s = S.load()
        self.assertEqual(s.theme, "light")
        self.assertEqual(s.schema_version, S.SCHEMA_VERSION)

    def test_corrupt_file_falls_back_and_keeps_backup(self):
        path = paths.settings_path()
        path.write_text("{not json", encoding="utf-8")
        self.assertEqual(S.load(), S.Settings())
        self.assertTrue(Path(str(path) + ".bad").exists() or path.with_suffix(".json.bad").exists())

    def test_save_leaves_no_temp_file(self):
        S.save(S.Settings())
        self.assertFalse(paths.settings_path().with_suffix(".json.tmp").exists())

    def test_output_dir_resolution(self):
        self.assertEqual(S.Settings().resolved_output_dir(), paths.default_output_dir())
        self.assertEqual(S.Settings(output_dir="/x/y").resolved_output_dir(), Path("/x/y"))

    def test_numeric_coercion_and_ranges(self):
        self.assertEqual(S.Settings.coerce("http_retries", "5"), 5)
        self.assertEqual(S.Settings.coerce("http_timeout", "12.5"), 12.5)
        with self.assertRaises(S.SettingsError):
            S.Settings.coerce("http_retries", "99")
        with self.assertRaises(S.SettingsError):
            S.Settings.coerce("http_timeout", "fast")

    def test_numeric_defaults(self):
        s = S.Settings()
        self.assertEqual((s.http_timeout, s.http_retries, s.http_cache_hours), (25.0, 3, 24))

    def test_migration_v1_to_v2_keeps_values_and_adds_defaults(self):
        paths.settings_path().write_text(json.dumps({"schema_version": 1, "theme": "light"}), encoding="utf-8")
        s = S.load()
        self.assertEqual((s.theme, s.schema_version, s.http_retries), ("light", 2, 3))


if __name__ == "__main__":
    unittest.main()


class Step35Defaults(unittest.TestCase):
    def test_artist_picture_off_and_album_artist_on(self):
        s = S.Settings()
        self.assertFalse(s.embed_artist_picture)
        self.assertTrue(s.album_artist_from_credit)
        self.assertEqual(S.Settings.coerce("embed_artist_picture", "on"), True)

    def test_primary_artist(self):
        from app.core.tagger.common import primary_artist

        self.assertEqual(primary_artist("TAK, DORIDORI"), "TAK")
        self.assertEqual(primary_artist("Kurousa-P feat. Hatsune Miku"), "Kurousa-P")
        self.assertIsNone(primary_artist(""))
        self.assertIsNone(primary_artist(None))
