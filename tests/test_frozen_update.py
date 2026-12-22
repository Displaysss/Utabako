import hashlib
import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from app.core.download import frozen_update


class FrozenUpdateTest(unittest.TestCase):
    def test_the_wheel_is_checked_and_unpacked(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as z:
            z.writestr("yt_dlp/version.py", "__version__ = '2099.01.01'")
        blob = buffer.getvalue()
        meta = {"info": {"version": "2099.01.01"}, "urls": [
            {"filename": "yt_dlp-py3-none-any.whl", "url": "wheel", "digests": {"sha256": hashlib.sha256(blob).hexdigest()}}]}
        get = lambda url: blob if url == "wheel" else json.dumps(meta).encode()
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"UTABAKO_HOME": home}):
            self.assertIn("installed", frozen_update.update(get=get))
            self.assertTrue(Path(home, "pylib", "yt_dlp", "version.py").is_file())
            meta["urls"][0]["digests"]["sha256"] = "0"
            with mock.patch.object(frozen_update.ytdlp, "ytdlp_version", return_value=None):
                self.assertRaises(RuntimeError, frozen_update.update, get=get)
