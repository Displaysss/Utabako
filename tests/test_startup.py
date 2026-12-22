import subprocess
import sys
import unittest
from pathlib import Path

CHECK = """
import sys
import app.core.service, app.core.library, app.core.manualsync, app.core.meta.links
bad = [m for m in ("app.core.pipeline", "app.core.http", "httpx", "yt_dlp", "ytmusicapi", "torch", "PIL") if m in sys.modules]
print(",".join(bad))
"""


class StartupImportsTest(unittest.TestCase):
    def test_what_the_window_imports_stays_light(self):
        done = subprocess.run([sys.executable, "-c", CHECK], cwd=Path(__file__).resolve().parents[1],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, ""), done.stderr)
