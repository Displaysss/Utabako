import json
import zipfile
from pathlib import Path

from app.core import themefile
from app.core.settings import Settings, SettingsError
from tests.helpers import TempHome


class ThemeFileTest(TempHome):
    def test_round_trip_with_pictures(self):
        picture = Path(self.home) / "a.png"
        picture.write_bytes(b"picture")
        target = Path(self.home) / "t.utheme"
        themefile.export_theme(Settings(accent="#123456", page_backgrounds=json.dumps({"queue": str(picture)})), target)
        changes = themefile.import_theme(target)
        self.assertEqual(changes["accent"], "#123456")
        saved = themefile.page_pictures(changes["page_backgrounds"])["queue"]
        self.assertEqual(Path(saved).read_bytes(), b"picture")

    def test_a_broken_file_is_refused(self):
        bad = Path(self.home) / "bad.utheme"
        bad.write_bytes(b"not a zip")
        with self.assertRaises(SettingsError):
            themefile.import_theme(bad)
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr("theme.json", json.dumps({"accent": "nope"}))
        with self.assertRaises(SettingsError):
            themefile.import_theme(bad)
