import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from app.cli.main import main
from app.core.download import tools as tl
from app.core.download import ytdlp as yd
from app.core.http import HttpError
from app.core.settings import Settings
from tests.helpers import TempHome

HOME = Path("/home/u")
WIN = dict(platform="win32", home=Path("C:/Users/u"), env={"LOCALAPPDATA": "C:/Users/u/AppData/Local"},
           project_root=Path("C:/app"), data_dir=Path("C:/data"))
WIN_NO_PLATFORM = {k: v for k, v in WIN.items() if k != "platform"}


def runner_for(versions):
    def run(cmd, **kw):
        return SimpleNamespace(returncode=0, stdout=versions.get(cmd[0], ""), stderr="")
    return run


class ParseTest(unittest.TestCase):
    def test_ffmpeg_version(self):
        self.assertEqual(tl.parse_ffmpeg_version("ffmpeg version 7.1-full_build-www.gyan.dev Copyright (c) 2000-2024"), "7.1-full_build-www.gyan.dev")
        self.assertIsNone(tl.parse_ffmpeg_version("garbage"))

    def test_js_version(self):
        self.assertEqual(tl.parse_js_version("v22.3.0"), "22.3.0")
        self.assertEqual(tl.parse_js_version("deno 2.1.4 (stable, release, x86_64-pc-windows-msvc)"), "2.1.4")
        self.assertIsNone(tl.parse_js_version(""))

    def test_version_compare(self):
        self.assertEqual(tl.version_key("2026.12.12"), (2026, 12, 12))
        self.assertEqual(tl.version_key("2026.12.12.post1"), (2026, 12, 12))
        self.assertEqual(tl.version_key(None), ())
        self.assertTrue(tl.is_newer("2026.12.13", "2026.12.12"))
        self.assertTrue(tl.is_newer("2027.1.1", "2026.12.31"))
        self.assertFalse(tl.is_newer("2026.12.12", "2026.12.12"))
        self.assertFalse(tl.is_newer("2026.11.1", "2026.12.12"))
        self.assertFalse(tl.is_newer(None, "2026.12.12"))
        self.assertTrue(tl.is_newer("2026.12.12", None))


class CandidateTest(unittest.TestCase):
    def test_windows_places(self):
        dirs = [str(p).replace("\\", "/") for p, _ in tl.candidate_dirs("ffmpeg", **WIN)]
        self.assertIn("C:/Users/u/AppData/Local/Microsoft/WinGet/Links", dirs)
        self.assertIn("C:/data/tools/ffmpeg/bin", dirs)
        self.assertIn("C:/app/tools", dirs)
        self.assertTrue(any(d.endswith("scoop/shims") for d in dirs))

    def test_deno_installer_folder_for_js(self):
        dirs = [str(p).replace("\\", "/") for p, _ in tl.candidate_dirs("js", **WIN)]
        self.assertIn("C:/Users/u/.deno/bin", dirs)

    def test_posix_places(self):
        dirs = [str(p) for p, _ in tl.candidate_dirs("ffmpeg", platform="linux", home=HOME, env={}, project_root=Path("/app"), data_dir=Path("/data"))]
        self.assertIn("/opt/homebrew/bin", dirs)
        self.assertNotIn("C:/ffmpeg/bin", dirs)


class FindFfmpegTest(unittest.TestCase):
    def find(self, files=(), on_path=None, setting="", versions=None, platform="linux"):
        files = set(files)
        which = lambda n: on_path.get(n) if on_path else None
        return tl.find_ffmpeg(setting, which=which, isfile=lambda p: p in files or p.replace("\\", "/") in files,
                              runner=runner_for(versions or {}), platform=platform,
                              home=HOME, env={}, project_root=Path("/app"), data_dir=Path("/data"))

    def test_on_path(self):
        info = self.find(on_path={"ffmpeg": "/usr/bin/ffmpeg", "ffprobe": "/usr/bin/ffprobe"}, versions={"/usr/bin/ffmpeg": "ffmpeg version 7.1 Copyright"})
        self.assertTrue(info.found)
        self.assertEqual((info.version, info.source, info.on_path, info.location, info.note), ("7.1", "PATH", True, None, ""))

    def test_setting_file_beats_path(self):
        info = self.find(files={"/opt/ff/ffmpeg", "/opt/ff/ffprobe"}, on_path={"ffmpeg": "/usr/bin/ffmpeg"}, setting="/opt/ff/ffmpeg")
        self.assertEqual((info.path, info.source), ("/opt/ff/ffmpeg", "setting"))
        self.assertEqual(info.location, "/opt/ff")

    def test_setting_folder_and_bin_subfolder(self):
        self.assertEqual(self.find(files={"/opt/ff/ffmpeg", "/opt/ff/ffprobe"}, setting="/opt/ff").path, "/opt/ff/ffmpeg")
        self.assertEqual(self.find(files={"/opt/ff/bin/ffmpeg", "/opt/ff/bin/ffprobe"}, setting="/opt/ff").path, "/opt/ff/bin/ffmpeg")

    def test_bad_setting_falls_back_to_path(self):
        info = self.find(on_path={"ffmpeg": "/usr/bin/ffmpeg"}, setting="/nowhere")
        self.assertEqual(info.source, "PATH")

    def test_a_setting_pointing_at_another_program_is_ignored(self):
        info = self.find(files={"/opt/ff/notepad"}, setting="/opt/ff/notepad")
        self.assertFalse(info.found)

    def test_found_in_a_usual_folder(self):
        info = self.find(files={"/opt/homebrew/bin/ffmpeg", "/opt/homebrew/bin/ffprobe"})
        self.assertEqual((info.path, info.source, info.on_path), ("/opt/homebrew/bin/ffmpeg", "Homebrew", False))
        self.assertEqual(info.location, "/opt/homebrew/bin")

    def test_not_found(self):
        info = self.find()
        self.assertFalse(info.found)
        self.assertIn("winget install ffmpeg", info.note)
        self.assertIsNone(info.location)

    def test_missing_ffprobe_is_noted(self):
        info = self.find(files={"/opt/homebrew/bin/ffmpeg"})
        self.assertTrue(info.found)
        self.assertIn("ffprobe", info.note)

    def test_windows_exe_names(self):
        links = "C:/Users/u/AppData/Local/Microsoft/WinGet/Links"
        files = {f"{links}/ffmpeg.exe", f"{links}/ffprobe.exe"}
        info = tl.find_ffmpeg("", which=lambda n: None, runner=runner_for({}), platform="win32",
                              isfile=lambda p: p.replace("\\", "/") in files, **WIN_NO_PLATFORM)
        self.assertTrue(info.found)
        self.assertEqual(info.source, "winget")
        self.assertEqual(info.note, "")

    def test_version_command_failure_keeps_the_path(self):
        def boom(cmd, **kw):
            raise OSError("cannot run")

        info = tl.find_ffmpeg("", which=lambda n: "/usr/bin/" + n, isfile=lambda p: True, runner=boom, platform="linux")
        self.assertTrue(info.found)
        self.assertIsNone(info.version)


class FindJsTest(unittest.TestCase):
    def find(self, files=(), on_path=None, versions=None, platform="win32"):
        files = set(files)
        kw = WIN_NO_PLATFORM if platform == "win32" else dict(home=HOME, env={}, project_root=Path("/app"), data_dir=Path("/data"))
        return tl.find_js_runtime(which=lambda n: (on_path or {}).get(n), isfile=lambda p: p.replace("\\", "/") in files,
                                  runner=runner_for(versions or {}), platform=platform, **kw)

    def test_deno_on_path_needs_no_configuration(self):
        info = self.find(on_path={"deno": "/bin/deno"}, versions={"/bin/deno": "deno 2.1.4 (stable)"})
        self.assertEqual((info.name, info.version, info.on_path), ("deno", "2.1.4", True))
        self.assertIsNone(tl.ytdlp_js_runtimes(info))

    def test_deno_off_path_is_passed_to_yt_dlp(self):
        info = self.find(files={"C:/Users/u/.deno/bin/deno.exe"})
        self.assertEqual((info.name, info.source), ("deno", "Deno installer"))
        self.assertEqual(tl.ytdlp_js_runtimes(info), {"deno": {"path": info.path}})

    def test_deno_beats_node(self):
        info = self.find(on_path={"node": "/bin/node"}, files={"C:/Users/u/.deno/bin/deno.exe"})
        self.assertEqual(info.name, "deno")

    def test_only_node(self):
        info = self.find(on_path={"node": "/bin/node"}, versions={"/bin/node": "v22.3.0"}, platform="linux")
        self.assertEqual((info.name, info.version), ("node", "22.3.0"))
        self.assertIn("only node", info.note)
        self.assertEqual(tl.ytdlp_js_runtimes(info), {"node": {"path": "/bin/node"}})

    def test_qjs_maps_to_yt_dlps_quickjs_name(self):
        info = self.find(on_path={"qjs": "/bin/qjs"}, platform="linux")
        self.assertEqual(info.name, "quickjs")

    def test_none(self):
        info = self.find(platform="linux")
        self.assertFalse(info.found)
        self.assertIn("DenoLand.Deno", info.note)
        self.assertIsNone(tl.ytdlp_js_runtimes(info))


class LatestVersionTest(unittest.TestCase):
    def test_reads_pypi(self):
        http = mock.Mock()
        http.get_json.return_value = {"info": {"version": "2026.12.20"}}
        self.assertEqual(tl.latest_version(http), "2026.12.20")
        self.assertIn("pypi.org/pypi/yt-dlp/json", http.get_json.call_args.args[0])

    def test_offline_gives_none(self):
        http = mock.Mock()
        http.get_json.side_effect = HttpError(0, "u", "offline")
        self.assertIsNone(tl.latest_version(http))

    def test_missing_httpx_gives_none(self):
        http = mock.Mock()
        http.get_json.side_effect = ModuleNotFoundError("No module named 'httpx'")
        self.assertIsNone(tl.latest_version(http))

    def test_odd_answer_gives_none(self):
        http = mock.Mock()
        http.get_json.return_value = {"nope": 1}
        self.assertIsNone(tl.latest_version(http))


class ProbeTest(unittest.TestCase):
    def test_failure_parsing(self):
        self.assertEqual(tl.parse_probe_failure("error [format]: no audio\n; ERROR: x"), ("format", "no audio"))
        self.assertEqual(tl.parse_probe_failure("error: cannot download 'x'"), ("", "cannot download 'x'"))
        self.assertEqual(tl.parse_probe_failure("")[0], "")
        self.assertEqual(tl.parse_probe_failure("error [network]: Could not reach YouTube.  (can be retried)"), ("network", "Could not reach YouTube."))

    def runner(self, rc=0, stderr="", write=True):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            if write:
                out = Path(cmd[cmd.index("--out") + 1]) / "probe.mp3"
                out.write_bytes(b"x" * 2048)
            return SimpleNamespace(returncode=rc, stdout="", stderr=stderr)

        run.calls = calls
        return run

    def test_success(self):
        r = self.runner()
        res = tl.probe_ytdlp(runner=r, ffmpeg="/ff")
        self.assertTrue(res.ok)
        self.assertEqual(res.size, 2048)
        cmd = r.calls[0]
        self.assertEqual(cmd[2:4], ["download", tl.PROBE_VIDEO_ID])
        self.assertIn("--ffmpeg", cmd)

    def test_failure_keeps_the_kind(self):
        res = tl.probe_ytdlp(runner=self.runner(rc=1, stderr="error [format]: no audio", write=False))
        self.assertFalse(res.ok)
        self.assertEqual((res.kind, res.message), ("format", "no audio"))

    def test_exit_zero_without_a_file_is_a_failure(self):
        self.assertFalse(tl.probe_ytdlp(runner=self.runner(rc=0, write=False)).ok)

    def test_timeout(self):
        def run(cmd, **kw):
            raise subprocess.TimeoutExpired(cmd, 1)

        res = tl.probe_ytdlp(runner=run, timeout=1)
        self.assertEqual(res.kind, "network")


class UpdateTest(unittest.TestCase):
    def setUp(self):
        self.pip = []
        self.fail_pip = set()

    def runner(self, cmd, **kw):
        if "pip" in cmd:
            spec = cmd[cmd.index("-U") + 1]
            self.pip.append(spec)
            return SimpleNamespace(returncode=1 if spec in self.fail_pip else 0, stdout="ok", stderr="boom" if spec in self.fail_pip else "")
        return SimpleNamespace(returncode=0, stdout="2026.12.20\n", stderr="")

    def update(self, installed="2026.12.12", latest="2026.12.20", probe=None, **kw):
        return tl.update_ytdlp(runner=self.runner, installed=lambda: installed, latest=lambda: latest,
                               probe=probe or (lambda: tl.ProbeResult(True, 3.0, size=5000)), **kw)

    def test_up_to_date(self):
        rep = self.update(latest="2026.12.12")
        self.assertEqual(rep.action, "none")
        self.assertEqual(self.pip, [])

    def test_check_only(self):
        rep = self.update(check_only=True)
        self.assertEqual(rep.action, "available")
        self.assertEqual(self.pip, [])

    def test_update_with_good_probe(self):
        rep = self.update()
        self.assertEqual((rep.action, rep.after, rep.ok), ("updated", "2026.12.20", True))
        self.assertEqual(self.pip, ["yt-dlp[default]"])
        self.assertTrue(rep.probe.ok)

    def test_no_probe(self):
        called = []
        rep = self.update(run_probe=False, probe=lambda: called.append(1))
        self.assertEqual(rep.action, "updated")
        self.assertEqual(called, [])
        self.assertIsNone(rep.probe)

    def test_failed_probe_rolls_back(self):
        rep = self.update(probe=lambda: tl.ProbeResult(False, 2.0, "format", "no audio"))
        self.assertEqual((rep.action, rep.after, rep.ok), ("rolled_back", "2026.12.12", False))
        self.assertEqual(self.pip, ["yt-dlp[default]", "yt-dlp[default]==2026.12.12"])
        self.assertTrue(any("went back" in n for n in rep.notes))

    def test_environment_failure_does_not_roll_back(self):
        for kind in ("network", "ffmpeg", "js_runtime"):
            self.pip.clear()
            rep = self.update(probe=lambda k=kind: tl.ProbeResult(False, 2.0, k, "x"))
            self.assertEqual(rep.action, "updated", kind)
            self.assertEqual(self.pip, ["yt-dlp[default]"], kind)

    def test_rollback_failure_is_reported(self):
        self.fail_pip = {"yt-dlp[default]==2026.12.12"}
        rep = self.update(probe=lambda: tl.ProbeResult(False, 2.0, "other", "x"))
        self.assertEqual(rep.action, "failed")

    def test_system_managed_python_gets_a_clear_note(self):
        def run(cmd, **kw):
            return SimpleNamespace(returncode=1, stdout="", stderr="error: externally-managed-environment\n\n× This environment is externally managed")

        rep = tl.update_ytdlp(runner=run, installed=lambda: "2026.12.12", latest=lambda: "2026.12.20")
        self.assertEqual(rep.action, "failed")
        self.assertTrue(any("virtual environment" in n for n in rep.notes))

    def test_pip_failure(self):
        self.fail_pip = {"yt-dlp[default]"}
        rep = self.update()
        self.assertEqual((rep.action, rep.after), ("failed", "2026.12.12"))
        self.assertTrue(any("pip failed" in n for n in rep.notes))

    def test_not_installed_installs_without_rollback_target(self):
        rep = self.update(installed=None, probe=lambda: tl.ProbeResult(False, 1.0, "other", "x"))
        self.assertEqual(rep.action, "updated")
        self.assertEqual(self.pip, ["yt-dlp[default]"])

    def test_force_reinstalls(self):
        rep = self.update(latest="2026.12.12", force=True)
        self.assertEqual(rep.action, "updated")
        self.assertEqual(self.pip, ["yt-dlp[default]"])

    def test_unknown_latest_does_nothing_when_installed(self):
        rep = self.update(latest=None)
        self.assertEqual(rep.action, "none")
        self.assertTrue(any("offline" in n for n in rep.notes))


class OptionsAndSettingsTest(unittest.TestCase):
    def test_js_runtimes_option(self):
        opts = yd.build_options("mp3", Path("/w"), js_runtimes={"deno": {"path": "/x/deno"}})
        self.assertEqual(opts["js_runtimes"], {"deno": {"path": "/x/deno"}})
        self.assertNotIn("js_runtimes", yd.build_options("mp3", Path("/w")))

    def test_ffmpeg_path_setting(self):
        self.assertEqual(Settings().ffmpeg_path, "")
        self.assertEqual(Settings.coerce("ffmpeg_path", "  C:/ff/bin "), "C:/ff/bin")


class CliToolsTest(TempHome):
    def run_cli(self, *argv, patches=()):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def fakes(self, ffmpeg=True, deno_on_path=True):
        ff = tl.ToolInfo("ffmpeg", "/ff/ffmpeg", "7.1", "PATH", on_path=True) if ffmpeg else tl.ToolInfo("ffmpeg", note="not found")
        js = tl.ToolInfo("deno", "/d/deno", "2.1", "PATH" if deno_on_path else "Deno installer", on_path=deno_on_path)
        return [mock.patch.object(tl, "find_ffmpeg", lambda *a, **k: ff), mock.patch.object(tl, "find_js_runtime", lambda *a, **k: js)]

    def test_status(self):
        j = Path(self.home) / "t.json"
        code, out, _ = self.run_cli("tools", "--json", str(j), patches=self.fakes())
        self.assertEqual(code, 0)
        self.assertIn("ffmpeg: 7.1", out)
        self.assertIn("JavaScript runtime: 2.1", out)
        data = json.loads(j.read_text(encoding="utf-8"))
        self.assertTrue(data["ffmpeg"]["found"])

    def test_status_without_ffmpeg_exits_1(self):
        code, out, _ = self.run_cli("tools", "status", patches=self.fakes(ffmpeg=False))
        self.assertEqual(code, 1)
        self.assertIn("[WARN] ffmpeg", out)

    def test_update_check(self):
        rep = tl.UpdateReport("2026.12.12", "2026.12.20", "2026.12.12", "available")
        with mock.patch.object(tl, "update_ytdlp", lambda **kw: rep) as m:
            code, out, _ = self.run_cli("tools", "update", "--check", patches=self.fakes())
        self.assertEqual(code, 0)
        self.assertIn("update is available", out)

    def test_update_exit_codes(self):
        for action, expected in (("updated", 0), ("none", 0), ("rolled_back", 2), ("failed", 1)):
            rep = tl.UpdateReport("a", "b", "c", action)
            with mock.patch.object(tl, "update_ytdlp", lambda **kw: rep):
                code, _, _ = self.run_cli("tools", "update", patches=self.fakes())
            self.assertEqual(code, expected, action)

    def test_probe_command(self):
        with mock.patch.object(tl, "probe_ytdlp", lambda **kw: tl.ProbeResult(True, 2.5, size=40960)):
            code, out, _ = self.run_cli("tools", "probe", patches=self.fakes())
        self.assertEqual(code, 0)
        self.assertIn("probe ok", out)
        with mock.patch.object(tl, "probe_ytdlp", lambda **kw: tl.ProbeResult(False, 1.0, "format", "no audio")):
            code, out, _ = self.run_cli("tools", "probe", patches=self.fakes())
        self.assertEqual(code, 1)
        self.assertIn("probe failed [format]", out)

    def test_download_passes_off_path_ffmpeg_and_deno(self):
        seen = {}

        class Ydl:
            def __init__(self, options):
                seen.update(options)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def extract_info(self, url, download=True):
                out = Path(seen["outtmpl"]["default"]).parent / "dQw4w9WgXcQ.mp3"
                out.write_bytes(b"x")
                return {"id": "dQw4w9WgXcQ"}

        ff = tl.ToolInfo("ffmpeg", "/opt/ff/ffmpeg", "7.1", "winget", on_path=False)
        js = tl.ToolInfo("deno", "/home/u/.deno/bin/deno", "2.1", "Deno installer", on_path=False)
        patches = [mock.patch.object(tl, "find_ffmpeg", lambda *a, **k: ff), mock.patch.object(tl, "find_js_runtime", lambda *a, **k: js),
                   mock.patch.object(yd, "_default_factory", Ydl), mock.patch.object(yd.shutil, "which", lambda n: None),
                   mock.patch.object(yd.Path, "exists", lambda self: str(self) == "/opt/ff" or os.path.lexists(str(self)))]
        code, out, err = self.run_cli("download", "dQw4w9WgXcQ", "--out", str(Path(self.home) / "o"), patches=patches)
        self.assertEqual(code, 0, err)
        self.assertEqual(seen["ffmpeg_location"], "/opt/ff")
        self.assertEqual(seen["js_runtimes"], {"deno": {"path": "/home/u/.deno/bin/deno"}})


if __name__ == "__main__":
    unittest.main()
