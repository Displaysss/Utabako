import json
import unittest

from app.core import app_update


class AppUpdateTest(unittest.TestCase):
    def test_only_a_newer_tag_gives_a_link(self):
        get = lambda _url: json.dumps({"tag_name": "v0.2.0"}).encode()
        self.assertIsNotNone(app_update.check(get=get, current="0.1.87")[1])
        self.assertIsNone(app_update.check(get=get, current="0.2.0")[1])
