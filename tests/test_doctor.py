import importlib.util
import unittest
from unittest import mock

from app.core import doctor


class DoctorTest(unittest.TestCase):
    def test_old_python_fails(self):
        self.assertEqual(doctor.check_python((3, 8, 10))[0], "FAIL")

    def test_new_python_ok(self):
        self.assertEqual(doctor.check_python((3, 12, 5)), ("OK", "Python 3.12.5"))

    def test_minimum_boundary(self):
        self.assertEqual(doctor.check_python((3, 10, 0))[0], "OK")

    def test_missing_library_is_warning_not_failure(self):
        results = [("OK", "x"), ("WARN", "y")]
        self.assertFalse(doctor.has_failure(results))
        self.assertTrue(doctor.has_failure([("FAIL", "z")]))

    def _js(self, which, specs):
        real = importlib.util.find_spec

        def fake_spec(name, *a, **k):
            return specs[name] if name in specs else real(name, *a, **k)

        with mock.patch.object(doctor.shutil, "which", lambda n: which.get(n)), mock.patch.object(doctor.importlib.util, "find_spec", fake_spec):
            return doctor.check_js_runtime()

    def test_js_runtime_ok_with_deno_and_ejs(self):
        status, text = self._js({"deno": "/bin/deno"}, {"yt_dlp": object(), "yt_dlp_ejs": object()})
        self.assertEqual(status, "OK")
        self.assertIn("deno", text)

    def test_js_runtime_missing_is_a_warning_with_the_fix(self):
        status, text = self._js({}, {"yt_dlp": object(), "yt_dlp_ejs": object()})
        self.assertEqual(status, "WARN")
        self.assertIn("DenoLand.Deno", text)

    def test_other_runtime_is_a_warning(self):
        status, text = self._js({"node": "/bin/node"}, {"yt_dlp": object(), "yt_dlp_ejs": object()})
        self.assertEqual(status, "WARN")
        self.assertIn("node", text)

    def test_ejs_missing(self):
        status, text = self._js({"deno": "/bin/deno"}, {"yt_dlp": object(), "yt_dlp_ejs": None})
        self.assertEqual(status, "WARN")
        self.assertIn("yt-dlp[default]", text)

    def test_not_checked_without_ytdlp(self):
        status, text = self._js({"deno": "/bin/deno"}, {"yt_dlp": None})
        self.assertEqual(status, "WARN")
        self.assertIn("not installed", text)


if __name__ == "__main__":
    unittest.main()
