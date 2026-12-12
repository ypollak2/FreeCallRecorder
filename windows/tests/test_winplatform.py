#!/usr/bin/env python3
"""winplatform.py: process liveness and identity, killing, detaching, window flags, toasts.

Runs on the Mac (POSIX branches for real; Windows branches as pure functions or with the
platform switch patched) and on windows-latest, where the ctypes paths run for real.
"""

import base64
import json
import os
import re
import subprocess
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import helpers  # noqa: E402
import winplatform as wp  # noqa: E402

SLEEPER = [sys.executable, "-c", "import time; time.sleep(60)"]


def wait_gone(pid, secs=10):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if not wp.pid_alive(pid):
            return True
        time.sleep(0.05)
    return False


class PidAliveTest(unittest.TestCase):
    def test_live_child(self):
        p = subprocess.Popen(SLEEPER)
        try:
            self.assertTrue(wp.pid_alive(p.pid))
        finally:
            p.kill()
            p.wait()

    def test_reaped_child_is_dead(self):
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        self.assertFalse(wp.pid_alive(p.pid))

    def test_own_pid_and_nonsense(self):
        self.assertTrue(wp.pid_alive(os.getpid()))
        for bad in (0, -1, None, "", "abc", 2 ** 31 - 2):
            self.assertFalse(wp.pid_alive(bad), repr(bad))

    def test_windows_never_uses_os_kill(self):
        """A03: on Windows os.kill(pid, 0) TERMINATES the process; the nt path must not use it."""
        saved = wp.IS_NT, wp._nt_pid_alive, os.kill
        calls = []

        def no_kill(*a):
            raise AssertionError("os.kill called on the Windows path")

        try:
            wp.IS_NT = True
            wp._nt_pid_alive = lambda pid: calls.append(pid) or True
            os.kill = no_kill
            self.assertTrue(wp.pid_alive(1234))
            self.assertEqual(calls, [1234])
        finally:
            wp.IS_NT, wp._nt_pid_alive, os.kill = saved
        src = helpers.read_text(wp.__file__)
        nt_part = src[src.index("def _nt_pid_alive"):src.index("def pid_alive")]
        self.assertNotIn("os.kill", nt_part)


class IdentityTest(unittest.TestCase):
    """E20: a recycled pid must never be taken for our recorder."""

    def setUp(self):
        self.tmp = helpers.TempRoot()
        self.idf = os.path.join(self.tmp.path, "callrec.recorder.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_identity_is_stable_and_distinct(self):
        a = subprocess.Popen(SLEEPER)
        time.sleep(1.1)        # ps lstart has one-second resolution
        b = subprocess.Popen(SLEEPER)
        try:
            ia, ib = wp.process_identity(a.pid), wp.process_identity(b.pid)
            self.assertIsNotNone(ia)
            self.assertEqual(ia, wp.process_identity(a.pid))
            self.assertNotEqual(ia, ib)
        finally:
            for p in (a, b):
                p.kill()
                p.wait()
        self.assertIsNone(wp.process_identity(a.pid))

    def test_matches_only_the_recorded_process(self):
        p = subprocess.Popen(SLEEPER)
        try:
            data = wp.write_identity(self.idf, p.pid, dir="x")
            self.assertEqual(data["dir"], "x")
            self.assertTrue(wp.identity_matches(self.idf, p.pid))
            self.assertFalse(wp.identity_matches(self.idf, os.getpid()))   # other pid
        finally:
            p.kill()
            p.wait()
        self.assertFalse(wp.identity_matches(self.idf, p.pid))             # dead

    def test_unrelated_live_process_with_the_same_pid_is_not_ours(self):
        # what pid reuse looks like: the file names a live pid, but another creation time
        with open(self.idf, "w", encoding="utf-8") as f:
            json.dump({"pid": os.getpid(), "created": "Thu Jan  1 00:00:00 1970"}, f)
        self.assertFalse(wp.identity_matches(self.idf, os.getpid()))

    def test_no_identity_file_means_not_ours(self):
        self.assertFalse(wp.identity_matches(self.idf, os.getpid()))
        with open(self.idf, "w", encoding="utf-8") as f:
            f.write("{garbage")
        self.assertFalse(wp.identity_matches(self.idf, os.getpid()))

    def test_unreadable_creation_time_falls_back_to_liveness(self):
        with open(self.idf, "w", encoding="utf-8") as f:
            json.dump({"pid": os.getpid(), "created": None}, f)
        self.assertTrue(wp.identity_matches(self.idf, os.getpid()))


class KillTreeTest(unittest.TestCase):
    def test_kills_process_and_its_children(self):
        tmp = helpers.TempRoot()
        try:
            child_pid_file = os.path.join(tmp.path, "child.pid")
            code = ("import subprocess, sys, time\n"
                    f"c = subprocess.Popen({SLEEPER!r})\n"
                    f"open({child_pid_file!r}, 'w').write(str(c.pid))\n"
                    "time.sleep(60)\n")
            log = os.path.join(tmp.path, "out.log")
            parent = wp.spawn_detached([sys.executable, "-c", code], log)
            for _ in range(100):
                if os.path.exists(child_pid_file) and helpers.read_text(child_pid_file):
                    break
                time.sleep(0.05)
            child = int(helpers.read_text(child_pid_file))
            self.assertTrue(wp.pid_alive(child))
            wp.kill_tree(parent.pid)
            parent.wait(timeout=10)
            self.assertTrue(wait_gone(child), "child of the killed tree survived")
        finally:
            tmp.cleanup()


class SpawnDetachedTest(unittest.TestCase):
    def test_output_goes_to_file_and_stdin_is_empty(self):
        tmp = helpers.TempRoot()
        try:
            log = os.path.join(tmp.path, "x.log")
            code = ("import sys, os; print('in:', repr(sys.stdin.read())); "
                    "print('err', file=sys.stderr); "
                    "print('sid', os.getsid(0) == os.getpid() if hasattr(os, 'getsid') "
                    "else 'n/a')")
            p = wp.spawn_detached([sys.executable, "-c", code], log)
            p.wait(timeout=30)
            text = helpers.read_text(log)
            self.assertIn("in: ''", text)
            self.assertIn("err", text)
            if not helpers.IS_NT:
                self.assertIn("sid True", text)     # own session: no SIGHUP from the terminal
        finally:
            tmp.cleanup()

    def test_log_is_truncated_like_bash_redirect(self):
        tmp = helpers.TempRoot()
        try:
            log = os.path.join(tmp.path, "x.log")
            with open(log, "w") as f:
                f.write("old content\n")
            wp.spawn_detached([sys.executable, "-c", "print('new')"], log).wait(timeout=30)
            self.assertEqual(helpers.read_text(log).strip(), "new")
        finally:
            tmp.cleanup()


class CreationFlagsTest(unittest.TestCase):
    """E19: no console windows from background work."""

    def test_every_windows_child_gets_create_no_window(self):
        self.assertEqual(wp.no_window_kwargs(is_nt=True), {"creationflags": wp.CREATE_NO_WINDOW})
        self.assertEqual(wp.no_window_kwargs(is_nt=False), {})

    def test_detached_flags_never_detached_process(self):
        sets = wp.detached_flag_sets(is_nt=True)
        self.assertEqual(len(sets), 2)
        for flags in sets:
            self.assertTrue(flags & wp.CREATE_NO_WINDOW)
            self.assertTrue(flags & wp.CREATE_NEW_PROCESS_GROUP)
            self.assertFalse(flags & wp.DETACHED_PROCESS)
        self.assertTrue(sets[0] & wp.CREATE_BREAKAWAY_FROM_JOB)
        self.assertFalse(sets[1] & wp.CREATE_BREAKAWAY_FROM_JOB)
        self.assertEqual(wp.detached_flag_sets(is_nt=False), [])

    def test_children_are_started_through_the_helpers(self):
        """Every child process in the CLI and recorder goes through winplatform's run/popen/
        spawn_detached (which add the flags), never a bare subprocess call."""
        for name in ("callrec_win.py", "recorder.py"):
            src = helpers.read_text(os.path.join(helpers.WIN, name))
            bare = re.findall(r"subprocess\.(run|Popen|call|check_call|check_output)\(", src)
            self.assertEqual(bare, [], name)

    def test_inherited_streams_are_named_explicitly_on_windows(self):
        # CREATE_NO_WINDOW + no STARTF_USESTDHANDLES = the child prints into a hidden console
        def is_open(fd):
            try:
                os.fstat(fd)
                return True
            except OSError:
                return False
        # a stream the runner itself lacks (a CI step with no stdin) is left alone, not named
        want = {k: fd for k, fd in wp.STD_STREAMS if is_open(fd)}
        self.assertIn("stdout", want)
        kw = wp.inherit_std_kwargs({"creationflags": 1}, is_nt=True)
        self.assertEqual({k: kw[k] for k in ("stdin", "stdout", "stderr") if k in kw}, want)
        self.assertEqual(kw["creationflags"], 1)
        self.assertEqual(wp.inherit_std_kwargs({}, is_nt=False), {})
        given = {"stdout": subprocess.PIPE}
        self.assertEqual(wp.inherit_std_kwargs(dict(given), is_nt=True), given)
        self.assertEqual(wp.inherit_std_kwargs({"input": b"x"}, is_nt=True), {"input": b"x"})
        self.assertEqual(wp.inherit_std_kwargs({"capture_output": True}, is_nt=True),
                         {"capture_output": True})

    def test_a_child_run_through_the_helper_prints_into_our_stdout(self):
        """What callrec_win.call() relies on: a child that inherits our streams is heard."""
        code = ("import json, subprocess, sys; sys.path.insert(0, sys.argv[1]); "
                "import winplatform as wp; "
                "sys.exit(wp.run([sys.executable, '-c', "
                "'import sys; print(\"to-out\"); print(\"to-err\", file=sys.stderr)']).returncode)")
        p = subprocess.run([sys.executable, "-c", code, helpers.WIN],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.decode().split(), ["to-out"])
        self.assertEqual(p.stderr.decode().split(), ["to-err"])

    @unittest.skipUnless(helpers.IS_NT, "Windows only")
    def test_breakaway_fallback_really_starts_a_process(self):
        tmp = helpers.TempRoot()
        try:
            p = wp.spawn_detached([sys.executable, "-c", "print('ok')"],
                                  os.path.join(tmp.path, "l.log"))
            p.wait(timeout=30)
            self.assertEqual(p.returncode, 0)
        finally:
            tmp.cleanup()


class ToastTest(unittest.TestCase):
    """A16: the Windows notification is a PowerShell 5.1 WinRT toast, XML-escaped."""

    def test_script_escapes_everything(self):
        s = wp.toast_script("Title <b>&", "it's \"quoted\"", "שלום 'body' > x")
        doc = re.search(r"LoadXml\('(.*)'\)", s).group(1)
        self.assertNotIn("'", doc)                # no raw quote can end the PS string
        self.assertIn("Title &lt;b&gt;&amp;", doc)
        self.assertIn("it&#x27;s &quot;quoted&quot;", doc)
        self.assertIn("שלום &#x27;body&#x27; &gt; x", doc)
        from xml.dom import minidom
        minidom.parseString(doc.encode("utf-8"))  # well-formed XML
        self.assertIn("ToastNotificationManager]::CreateToastNotifier('", s)
        self.assertIn(wp.POWERSHELL_AUMID, s)

    def test_argv_uses_encoded_command_of_the_script(self):
        argv = wp.toast_argv("T", "S", "B", env={"SystemRoot": r"C:\Windows"})
        self.assertIn("-EncodedCommand", argv)
        self.assertIn("-NoProfile", argv)
        enc = argv[argv.index("-EncodedCommand") + 1]
        self.assertEqual(base64.b64decode(enc).decode("utf-16-le"), wp.toast_script("T", "S", "B"))
        self.assertTrue(argv[0].lower().endswith("powershell.exe"))

    def test_osascript_matches_bash(self):
        self.assertEqual(wp.osascript_argv("Transcript ready", "2026-08-14_1000-x", "Turns: 3"),
                         ["osascript", "-e", 'display notification "Turns: 3"       with title '
                                             '"Transcript ready" subtitle "2026-08-14_1000-x"'])

    def test_notify_cmd_override_gets_title_subtitle_body(self):
        tmp = helpers.TempRoot()
        try:
            log = os.path.join(tmp.path, "n.log")
            import shutil
            fake = os.path.join(tmp.path, "notify.py")
            shutil.copy(os.path.join(helpers.FAKES, "fake_log_call.py"), fake)
            env = dict(os.environ, CALLREC_NOTIFY_CMD=json.dumps([sys.executable, fake]),
                       FAKE_CALL_LOG=log)
            self.assertTrue(wp.notify("T", "S", "B ⚠", env=env))
            self.assertEqual(json.loads(helpers.read_text(log).splitlines()[0])["argv"],
                             ["T", "S", "B ⚠"])
        finally:
            tmp.cleanup()

    def test_notify_never_raises(self):
        env = {"CALLREC_NOTIFY_CMD": json.dumps(["/nonexistent/notifier"])}
        self.assertFalse(wp.notify("T", "S", "B", env=env))


class PathAndToolsTest(unittest.TestCase):
    def test_posix_appends_local_bin_like_bash(self):
        self.assertEqual(wp.augmented_path("/usr/bin:/bin", "/h", is_nt=False),
                         "/usr/bin:/bin:/h/.local/bin")
        self.assertEqual(wp.augmented_path("/h/.local/bin:/bin", "/h", is_nt=False),
                         "/h/.local/bin:/bin")

    def test_windows_prepends_tool_dirs(self):
        p = wp.augmented_path(r"C:\Windows\System32", r"C:\Users\u", r"C:\Users\u\AppData\Local",
                              is_nt=True)
        parts = p.split(";")
        self.assertEqual(parts[-1], r"C:\Windows\System32")
        joined = ";".join(parts[:-1])
        for d in (".local", "bin", "FreeCallRecorder", "ffmpeg", "whisper"):
            self.assertIn(d, joined)

    def test_parse_cmd(self):
        self.assertEqual(wp.parse_cmd('["py", "x.py"]'), ["py", "x.py"])
        self.assertEqual(wp.parse_cmd("/usr/bin/ffmpeg"), ["/usr/bin/ffmpeg"])
        self.assertIsNone(wp.parse_cmd("[broken"))
        self.assertIsNone(wp.parse_cmd("[]"))
        self.assertIsNone(wp.parse_cmd(""))

    def test_find_tool_override_then_path(self):
        env = {"PATH": "/nowhere", "X_CMD": '["a", "b"]'}
        self.assertEqual(wp.find_tool("ffmpeg", "X_CMD", env=env), ["a", "b"])
        self.assertIsNone(wp.find_tool("definitely-not-a-tool", None, env=env))

    def test_default_output_name_without_devices_is_question_mark(self):
        if helpers.IS_NT:
            self.assertIsInstance(wp.default_output_name(), str)   # pycaw or "?"
        else:
            saved = os.environ["PATH"]
            try:
                os.environ["PATH"] = "/usr/bin:/bin"     # no setout: nothing is ever switched
                self.assertEqual(wp.default_output_name(), "?")
            finally:
                os.environ["PATH"] = saved

    def test_atomic_write_is_utf8_lf(self):
        tmp = helpers.TempRoot()
        try:
            p = os.path.join(tmp.path, "a.json")
            wp.atomic_write(p, "שלום\nx\n")
            self.assertEqual(helpers.read_bytes(p), "שלום\nx\n".encode("utf-8"))
            self.assertFalse(os.path.exists(p + ".tmp"))
        finally:
            tmp.cleanup()


class ShortPathAndNewlineTest(unittest.TestCase):
    def test_short_path_ascii_unchanged(self):
        self.assertEqual(wp.short_path(HERE), HERE)

    def test_short_path_non_ascii_still_opens(self):
        import tempfile
        with tempfile.TemporaryDirectory() as root:
            d = os.path.join(root, "\u05e9\u05d9\u05d7\u05d5\u05ea")   # Hebrew folder name
            os.makedirs(d)
            f = os.path.join(d, "model.bin")
            with open(f, "wb") as fh:
                fh.write(b"x")
            got = wp.short_path(f)
            if os.name != "nt":
                self.assertEqual(got, f)
            self.assertTrue(os.path.exists(got), got)

    def test_cli_prints_lf_only(self):
        # Git Bash scripts and the tray read callrec's output; a CRLF would leave "idle\r".
        import tempfile
        with tempfile.TemporaryDirectory() as root:
            rc, out, err = helpers.run_cli(["status"], helpers.base_env(root))
            self.assertEqual(rc, 0, err)
            self.assertIn("idle", out)
            self.assertNotIn("\r", out)


if __name__ == "__main__":
    unittest.main(verbosity=1)
