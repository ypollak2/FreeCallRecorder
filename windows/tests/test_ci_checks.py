"""The CI assertions must be able to fail: a check that passes everything proves nothing.
Also keeps install.ps1 and the CI log check in step (every message the check waits for is one
the installer prints), and pins the installer's PowerShell 5.1 / cmd.exe constraints that
cannot be run on a Mac."""

import os
import contextlib
import io
import re
import socket
import unittest

import ci_checks

HERE = os.path.dirname(os.path.abspath(__file__))
WIN = os.path.dirname(HERE)


def read(name):
    with open(os.path.join(WIN, name), "rb") as f:
        return f.read()


GOOD = ("[00:00:00] Me: Good morning, thanks for calling.\n"
        "[00:00:02] Them: Hello, the report is finished.\n"
        "[00:00:04] Me: Great, please send it on Friday.\n"
        "[00:00:06] Them: Sure, I will email it tonight.\n")


class TranscriptCheck(unittest.TestCase):
    def test_accepts_the_expected_shape(self):
        info = ci_checks.check_transcript(GOOD)
        self.assertEqual(info["first_them_s"], 2)
        self.assertEqual(info["speakers"], ["Me", "Them", "Me", "Them"])
        # what whisper+VAD really produce on the fixtures: one segment per track
        ci_checks.check_transcript("[00:00:00] Me: a b\n[00:00:02] Them: c d\n")

    def test_rejects(self):
        bad = {
            "empty": "",
            "no Them": "[00:00:00] Me: hi\n",
            "no Me": "[00:00:02] Them: hi\n",
            "Them first": "[00:00:00] Them: hi\n[00:00:01] Me: yo\n",
            "no VAD offset": "[00:00:00] Me: hi\n[00:00:00] Them: yo\n",
            "out of order": "[00:00:00] Me: a\n[00:00:05] Them: b\n[00:00:03] Me: c\n",
            "unlabelled": "[00:00:00] Me: a\nsomething else\n",
            "empty text": "[00:00:00] Me: \n[00:00:02] Them: b\n",
        }
        for why, text in bad.items():
            with self.subTest(why):
                with self.assertRaises(ci_checks.CheckFailed):
                    ci_checks.check_transcript(text)


FIRST_LOG = """==> python
   creating venv from C:\\Python312\\python.exe
==> dependencies
   downloading ffmpeg (x.zip)
==> whisper models
   downloading ggml-tiny.bin
==> cli
==> calls folder: C:\\Users\\r\\Calls
==> claude skill
==> tray app
   added to the Start menu
   added to Startup (starts with Windows)

Done.
"""

AGAIN_LOG = """==> python
   venv exists
   python packages up to date
==> dependencies
   Visual C++ runtime exists
   ffmpeg exists
   whisper-cli exists (b5907)
==> whisper models
   ggml-tiny.bin exists
   ggml-silero-v5.1.2.bin exists
==> cli
==> calls folder: C:\\Users\\r\\Calls
   CLAUDE.md exists, leaving it alone
==> claude skill
==> tray app
   already in the Start menu
   already in Startup

Done.
"""


class InstallLogCheck(unittest.TestCase):
    def test_accepts(self):
        ci_checks.check_install_log(FIRST_LOG, "first")
        ci_checks.check_install_log(AGAIN_LOG, "again")
        ci_checks.check_install_log(AGAIN_LOG.replace("   already in Startup\n", ""), "no-login")

    def test_rejects(self):
        cases = [
            (FIRST_LOG.replace("==> claude skill\n", ""), "first"),
            (FIRST_LOG.replace("Done.", ""), "first"),
            (FIRST_LOG.replace("   added to Startup (starts with Windows)\n", ""), "first"),
            (FIRST_LOG + "==> audio routing\n", "first"),
            (AGAIN_LOG.replace("CLAUDE.md exists, leaving it alone", ""), "again"),
            (AGAIN_LOG + "   downloading ggml-tiny.bin\n", "again"),
            (AGAIN_LOG + "   creating venv from C:\\x\n", "again"),
            (AGAIN_LOG, "no-login"),
            (FIRST_LOG, "no-login"),
        ]
        for i, (text, run) in enumerate(cases):
            with self.subTest(i=i, run=run):
                with self.assertRaises(ci_checks.CheckFailed):
                    ci_checks.check_install_log(text, run)

    def test_every_awaited_message_is_one_the_installer_prints(self):
        ps1 = read("install.ps1").decode("ascii")
        for section in ci_checks.INSTALL_SECTIONS:
            self.assertIn(f'Say "{section}', ps1)
        for msg in ["CLAUDE.md exists, leaving it alone", "venv exists",
                    "python packages up to date", "already in Startup",
                    "already in the Start menu", "added to Startup", "Done."]:
            self.assertIn(msg, ps1)
        self.assertIn('Say "   $ModelName exists"', ps1)
        self.assertIn('Say "   $VadName exists"', ps1)
        self.assertIn('Say "   ffmpeg exists"', ps1)
        self.assertIn('Say "   whisper-cli exists', ps1)
        self.assertIn("'ggml-tiny.bin'", ps1)
        self.assertIn("'ggml-silero-v5.1.2.bin'", ps1)


class ConnectCheck(unittest.TestCase):
    """The D09 offline proof rests on this probe: it must tell a reachable port from an
    unreachable one in both directions, or a firewall that blocks nothing would pass."""

    def run_main(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = ci_checks.main(list(argv))
        return rc, out.getvalue()

    def test_open_port(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(16)                  # never accepted: the backlog must hold both probes
        port = str(srv.getsockname()[1])
        try:
            self.assertEqual(self.run_main("connect", "127.0.0.1", port, "--expect", "open")[0], 0)
            rc, out = self.run_main("connect", "127.0.0.1", port, "--expect", "blocked")
            self.assertEqual(rc, 1)
            self.assertIn("is reachable", out)
        finally:
            srv.close()

    def test_unreachable_port(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = str(s.getsockname()[1])
        s.close()                       # nothing listens there now: connect is refused
        rc, out = self.run_main("connect", "127.0.0.1", port, "--expect", "blocked",
                                "--timeout", "3")
        self.assertEqual(rc, 0)
        self.assertIn("OK blocked", out)
        rc, out = self.run_main("connect", "127.0.0.1", port, "--expect", "open",
                                "--timeout", "3")
        self.assertEqual(rc, 1)
        self.assertIn("unreachable", out)


class OfflineWorkflow(unittest.TestCase):
    """windows.yml's D09 steps: blocked between the real-whisper step and the upload, the
    transcription mirrors the online one, and the firewall is restored even on failure."""

    def steps(self):
        with open(os.path.join(os.path.dirname(WIN), ".github", "workflows", "windows.yml"),
                  encoding="utf-8") as f:
            text = f.read()
        parts = re.split(r"(?m)^      - (?=name: |uses: )", text)[1:]
        return [(re.match(r"(?:name|uses): (.*)", p).group(1).strip(), p) for p in parts]

    def test_order_and_shape(self):
        steps = self.steps()
        names = [n for n, _ in steps]
        online = names.index("Real whisper on the fixtures (callrec.cmd transcribe)")
        block = names.index("Offline (D09) - block outbound network and prove the block")
        run = names.index("Offline (D09) - real whisper with the network blocked")
        restore = names.index("Offline (D09) - restore the firewall and prove network is back")
        upload = names.index("Upload logs and transcripts")
        self.assertTrue(online < block < run < restore < upload, names)
        body = dict(steps)
        self.assertEqual(
            body[names[run]].split("run: ", 1)[1].strip(),
            body[names[online]].split("run: ", 1)[1].strip().replace(
                '"%CI_OUT%\\calls"', '"%CI_OUT%\\calls-offline"'))
        self.assertNotIn("\n        env:", body[names[online]])   # nothing to mirror beyond ci_checks
        self.assertIn("if: always()", body[names[restore]])
        self.assertNotIn("if:", body[names[block]])
        for probe in ("--expect open", "--expect blocked"):
            self.assertIn(probe, body[names[block]])
            self.assertIn(probe, body[names[restore]])


class InstallerConstraints(unittest.TestCase):
    """What a Windows PowerShell 5.1 / cmd.exe run would trip over, checked statically."""

    def test_install_ps1_is_ascii(self):
        # 5.1 reads a BOM-less script in the ANSI code page: one UTF-8 arrow and a string breaks
        data = read("install.ps1")
        bad = [i for i, b in enumerate(data) if b > 0x7E or (b < 0x20 and b not in (9, 10, 13))]
        self.assertEqual(bad, [])

    def test_no_powershell_7_only_syntax(self):
        code = "\n".join(ln.split("#", 1)[0] for ln in
                         read("install.ps1").decode("ascii").splitlines())
        self.assertNotIn("??", code)                      # null-coalescing (7.0)
        self.assertNotRegex(code, r"\)\s*&&|\)\s*\|\|")   # pipeline chain operators (7.0)
        self.assertNotRegex(code, r"\s\?\s.*\s:\s")       # ternary (7.0)
        self.assertNotIn("-Parallel", code)
        self.assertIn("$ErrorActionPreference = 'Stop'", code)

    def test_whisper_pin(self):
        ps1 = read("install.ps1").decode("ascii")
        self.assertIn("$WhisperTag    = 'b5907'", ps1)
        self.assertRegex(ps1, r"\$WhisperSha256 = '[0-9a-f]{64}'")
        self.assertRegex(ps1, r"\$PySha256\s+= '[0-9a-f]{64}'")

    def test_install_cmd_has_no_labels(self):
        # a zip download keeps LF endings, and cmd.exe mis-finds labels in LF-only batch files
        text = read("install.cmd").decode("ascii")
        code = "\n".join(ln for ln in text.splitlines() if not re.match(r"(?i)\s*rem\b", ln))
        self.assertNotRegex(code, r"(?im)^\s*:|\bgoto\b|\bcall\s+:")
        self.assertIn('-ExecutionPolicy Bypass -File "%~dp0install.ps1" %*', text)

    def test_requirements_are_pinned(self):
        lines = [ln.strip() for ln in read("requirements.txt").decode("ascii").splitlines()]
        reqs = [ln for ln in lines if ln and not ln.startswith("#")]
        self.assertGreaterEqual(len(reqs), 6)
        for r in reqs:
            self.assertRegex(r, r"^[A-Za-z0-9_.-]+==[0-9][0-9.]*(; python_version [<>=]=? \"3\.\d+\")?$")
        names = {re.split(r"==", r)[0].lower() for r in reqs}
        self.assertTrue({"pyaudiowpatch", "pystray", "pillow", "pycaw", "comtypes",
                         "psutil"} <= names)


if __name__ == "__main__":
    unittest.main()
