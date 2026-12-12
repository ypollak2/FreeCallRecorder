#!/usr/bin/env python3
"""A18/A27: finding Claude Code, and handing it to analyze-call.py as CALLREC_CLAUDE_CMD.

The Mac bug this guards (a69efb8): the menu-bar app ran callrec with a PATH lacking
~/.local/bin, so every app-started analysis was skipped without a word. On Windows the same
failure has two more shapes -- the npm `.cmd` shim (unrunnable without cmd.exe, which also
mangles a multi-line prompt) and a tray started with Explorer's bare environment.
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import helpers  # noqa: E402
import winplatform as wp  # noqa: E402

spec = importlib.util.spec_from_file_location("analyze_call",
                                              os.path.join(helpers.BIN, "analyze-call.py"))
ac = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ac)

NPM_SHIM = r"""@ECHO off
GOTO start
:find_dp0
SET dp0=%~dp0
EXIT /b
:start
SETLOCAL
CALL :find_dp0

IF EXIST "%dp0%\node.exe" (
  SET "_prog=%dp0%\node.exe"
) ELSE (
  SET "_prog=node"
  SET PATHEXT=%PATHEXT:;.JS;=;%
)

endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  "%dp0%\node_modules\@anthropic-ai\claude-code\cli.js" %*
"""


class FakeFs:
    """A Windows file system as a set of paths, for find_claude(is_nt=True) on any OS."""

    def __init__(self, files, path_dirs, sep="\\"):
        self.files = set(files)
        self.path_dirs = path_dirs
        self.sep = sep

    def exists(self, p):
        return p in self.files

    def which(self, name, path=None):
        for d in self.path_dirs:
            p = d + self.sep + name
            if p in self.files:
                return p
        return None


class FindClaudeWindowsTest(unittest.TestCase):
    """The Windows lookup order, simulated (the real thing runs on windows-latest)."""

    HOME = r"C:\Users\u"
    APPDATA = r"C:\Users\u\AppData\Roaming"

    def env(self, **kw):
        return dict({"USERPROFILE": self.HOME, "APPDATA": self.APPDATA, "PATH": ""}, **kw)

    def find(self, fs, **env):
        return wp.find_claude(env=self.env(**env), is_nt=True, which=fs.which, exists=fs.exists)

    def test_claude_exe_on_path_wins(self):
        fs = FakeFs([r"C:\tools\claude.exe", self.HOME + r"\.local\bin\claude.exe"],
                    [r"C:\tools"])
        self.assertEqual(self.find(fs), [r"C:\tools\claude.exe"])

    def test_native_installer_location(self):
        fs = FakeFs([self.HOME + r"\.local\bin\claude.exe"], [])
        self.assertEqual(self.find(fs), [self.HOME + r"\.local\bin\claude.exe"])

    def test_npm_shim_is_parsed_and_run_with_node(self):
        tmp = helpers.TempRoot()
        try:
            shim_dir = os.path.join(tmp.path, "npm")
            os.makedirs(shim_dir)
            shim = os.path.join(shim_dir, "claude.cmd")
            with open(shim, "w", encoding="utf-8") as f:
                f.write(NPM_SHIM)
            self.assertEqual(wp._npm_shim_target(shim),
                             os.path.join(shim_dir, "node_modules", "@anthropic-ai",
                                          "claude-code", "cli.js"))
        finally:
            tmp.cleanup()

    def test_npm_install_found_via_appdata(self):
        npm = self.APPDATA + r"\npm"
        cli = npm + r"\node_modules\@anthropic-ai\claude-code\cli.js"
        fs = FakeFs([npm + r"\claude.cmd", cli, r"C:\node\node.exe"], [r"C:\node"])
        saved = wp._npm_shim_target
        try:
            wp._npm_shim_target = lambda shim: cli
            self.assertEqual(self.find(fs), [r"C:\node\node.exe", cli])
        finally:
            wp._npm_shim_target = saved

    def test_npm_node_beside_shim_is_preferred(self):
        npm = self.APPDATA + r"\npm"
        cli = npm + r"\node_modules\@anthropic-ai\claude-code\cli.js"
        fs = FakeFs([npm + r"\claude.cmd", cli, npm + r"\node.exe", r"C:\node\node.exe"],
                    [r"C:\node"])
        saved = wp._npm_shim_target
        try:
            wp._npm_shim_target = lambda shim: cli
            self.assertEqual(self.find(fs), [npm + r"\node.exe", cli])
        finally:
            wp._npm_shim_target = saved

    def test_npm_shim_pointing_at_an_exe(self):
        npm = self.APPDATA + r"\npm"
        exe = npm + r"\node_modules\@anthropic-ai\claude-code\bin\claude.exe"
        fs = FakeFs([npm + r"\claude.cmd", exe], [])
        saved = wp._npm_shim_target
        try:
            wp._npm_shim_target = lambda shim: exe
            self.assertEqual(self.find(fs), [exe])
        finally:
            wp._npm_shim_target = saved

    def test_nothing_installed(self):
        self.assertIsNone(self.find(FakeFs([], [])))

    def test_override_wins_and_bad_override_is_ignored(self):
        fs = FakeFs([self.HOME + r"\.local\bin\claude.exe"], [])
        self.assertEqual(self.find(fs, CALLREC_CLAUDE_CMD='["node", "x.js"]'), ["node", "x.js"])
        self.assertEqual(self.find(fs, CALLREC_CLAUDE_CMD="[oops"),
                         [self.HOME + r"\.local\bin\claude.exe"])


class FindClaudeRealFsTest(unittest.TestCase):
    @unittest.skipUnless(helpers.IS_NT, "Windows file system")
    def test_windows_native_location_on_disk(self):
        tmp = helpers.TempRoot()
        try:
            local_bin = os.path.join(tmp.path, ".local", "bin")
            os.makedirs(local_bin)
            exe = os.path.join(local_bin, "claude.exe")
            open(exe, "wb").close()
            env = {"USERPROFILE": tmp.path, "PATH": os.environ.get("SYSTEMROOT", "C:\\Windows")}
            self.assertEqual(wp.find_claude(env=env), [exe])
        finally:
            tmp.cleanup()


class FindClaudePosixTest(unittest.TestCase):
    @unittest.skipIf(helpers.IS_NT, "POSIX lookup")
    def test_path_lookup(self):
        tmp = helpers.TempRoot()
        try:
            d = os.path.join(tmp.path, "b")
            os.makedirs(d)
            helpers.mkexe(os.path.join(d, "claude"), "#!/bin/sh\n")
            self.assertEqual(wp.find_claude(env={"PATH": d}, is_nt=False),
                             [os.path.join(d, "claude")])
            self.assertIsNone(wp.find_claude(env={"PATH": "/usr/bin:/bin"}, is_nt=False))
        finally:
            tmp.cleanup()


class TrayEnvTest(unittest.TestCase):
    """A27: started with a bare environment (as the tray is), the CLI still finds claude in
    ~/.local/bin and the analysis is written. Mirrors tests/e2e.sh's app-PATH test."""

    def test_analyze_with_minimal_env(self):
        tmp = helpers.TempRoot()
        try:
            env = helpers.base_env(tmp.path, extra={"CALLREC_NO_ANALYZE": "",
                                                    "CALLREC_NO_PDF": "1"})
            home = env["USERPROFILE"] if helpers.IS_NT else env["HOME"]
            local_bin = os.path.join(home, ".local", "bin")
            os.makedirs(local_bin)
            if helpers.IS_NT:
                # a real claude.exe stand-in: a copy of the Python launcher would need its
                # DLLs, so the override carries the fake there (see helpers docstring)
                env["CALLREC_CLAUDE_CMD"] = json.dumps(helpers.fake_argv("fake_claude.py"))
            else:
                helpers.mkexe(os.path.join(local_bin, "claude"),
                              f'#!/bin/sh\nexec "{sys.executable}" '
                              f'"{os.path.join(helpers.FAKES, "fake_claude.py")}" "$@"\n')
            calls = env["CALLREC_DIR"]
            d = helpers.make_call(calls, "2026-08-14_1500-app-path")
            with open(os.path.join(d, "transcript.txt"), "w", encoding="utf-8") as f:
                for i in range(1, 7):
                    f.write(f"[00:00:0{i}] Me: line {i} of a call that is long enough to be "
                            "worth analysing\n")
            rc, out, err = helpers.run_cli(["analyze", d], env)
            self.assertEqual(rc, 0, err)
            text = helpers.read_text(os.path.join(d, "analysis.md"))
            self.assertIn("## Sentiment", text)
            self.assertIn("**Call type:** WORK", text)
        finally:
            tmp.cleanup()


class AnalyzeCallCmdTest(unittest.TestCase):
    """The guarded edit in bin/analyze-call.py: CALLREC_CLAUDE_CMD read at call time."""

    def setUp(self):
        self.saved = os.environ.get("CALLREC_CLAUDE_CMD")
        self.real_run = ac.subprocess.run

    def tearDown(self):
        ac.subprocess.run = self.real_run
        if self.saved is None:
            os.environ.pop("CALLREC_CLAUDE_CMD", None)
        else:
            os.environ["CALLREC_CLAUDE_CMD"] = self.saved

    def argv_used(self):
        seen = []

        def fake_run(argv, **kw):
            seen.append(argv)
            return subprocess.CompletedProcess(argv, 0, "WORK", "")

        ac.subprocess.run = fake_run
        ac.run_claude("Classify this", "text", 5)
        return seen[0]

    def test_unset_is_plain_claude(self):
        os.environ.pop("CALLREC_CLAUDE_CMD", None)
        self.assertEqual(self.argv_used(), ["claude", "-p", "Classify this"])

    def test_json_list_is_used(self):
        os.environ["CALLREC_CLAUDE_CMD"] = json.dumps(["C:\\node\\node.exe", "cli.js"])
        self.assertEqual(self.argv_used(), ["C:\\node\\node.exe", "cli.js", "-p", "Classify this"])

    def test_malformed_falls_back(self):
        for bad in ("[oops", '"claude"', "[]", "[1, 2]", '["", "x"]', "{}"):
            os.environ["CALLREC_CLAUDE_CMD"] = bad
            self.assertEqual(self.argv_used(), ["claude", "-p", "Classify this"], bad)

    def test_real_round_trip_through_a_fake(self):
        ac.subprocess.run = self.real_run
        os.environ["CALLREC_CLAUDE_CMD"] = json.dumps(helpers.fake_argv("fake_claude.py"))
        self.assertEqual(ac.run_claude("Classify this call", "transcript", 30), "WORK")

    def test_missing_program_reports_not_found(self):
        ac.subprocess.run = self.real_run
        os.environ["CALLREC_CLAUDE_CMD"] = json.dumps([os.path.join(helpers.REPO, "nope", "x")])
        self.assertIsNone(ac.run_claude("Classify", "t", 5))


if __name__ == "__main__":
    unittest.main(verbosity=1)
