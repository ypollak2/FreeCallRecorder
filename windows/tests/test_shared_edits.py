#!/usr/bin/env python3
"""The two guarded edits to shared Mac modules (PLAN.md section 2) leave the Mac unchanged.

bin/render-pdf.py: a Windows browser list, a proper file:// URL and a cleanup-tolerant
browser profile -- all only when os.name == "nt". bin/analyze-call.py's CALLREC_CLAUDE_CMD is
covered in test_claude_resolve.py.
"""

import importlib.util
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import helpers  # noqa: E402

spec = importlib.util.spec_from_file_location("render_pdf",
                                              os.path.join(helpers.BIN, "render-pdf.py"))
rp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rp)

MAC_BROWSERS = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
)


class RenderPdfTest(unittest.TestCase):
    def test_browser_list(self):
        if helpers.IS_NT:
            self.assertTrue(rp.BROWSERS[0].lower().endswith("msedge.exe"))
            self.assertTrue(any(b.lower().endswith("chrome.exe") for b in rp.BROWSERS))
            self.assertTrue(any(b.lower().endswith("brave.exe") for b in rp.BROWSERS))
        else:
            self.assertEqual(rp.BROWSERS, MAC_BROWSERS)

    def test_windows_browsers_order(self):
        got = rp.windows_browsers({"ProgramFiles(x86)": r"C:\PF86", "ProgramFiles": r"C:\PF",
                                   "LOCALAPPDATA": r"C:\U\L"})
        self.assertEqual(got[:2], (r"C:\PF86\Microsoft\Edge\Application\msedge.exe",
                                   r"C:\PF\Microsoft\Edge\Application\msedge.exe"))
        self.assertIn(r"C:\PF\Google\Chrome\Application\chrome.exe", got)
        self.assertIn(r"C:\U\L\Google\Chrome\Application\chrome.exe", got)
        self.assertIn(r"C:\PF\BraveSoftware\Brave-Browser\Application\brave.exe", got)
        self.assertEqual(rp.windows_browsers({}), ())

    def test_file_url(self):
        if helpers.IS_NT:
            self.assertEqual(rp.file_url(r"C:\Temp\a b.html"), "file:///C:/Temp/a%20b.html")
        else:
            self.assertEqual(rp.file_url("/tmp/a b.html"), "file:///tmp/a b.html")

    def test_print_pdf_argv_on_this_platform(self):
        seen = {}
        real = rp.subprocess.run

        def fake(argv, **kw):
            seen["argv"] = argv
            return subprocess.CompletedProcess(argv, 0, b"", b"")

        rp.subprocess.run = fake
        try:
            html = os.path.join(helpers.REPO, "x.html")
            self.assertFalse(rp.print_pdf("browser", html, os.path.join(helpers.REPO, "no.pdf")))
        finally:
            rp.subprocess.run = real
        self.assertEqual(seen["argv"][-1], rp.file_url(html))
        if not helpers.IS_NT:
            self.assertEqual(seen["argv"][-1], "file://" + html)
        self.assertTrue(any(a.startswith("--user-data-dir=") for a in seen["argv"]))

    def test_profile_is_a_plain_tempdir_off_windows(self):
        with rp.browser_profile() as d:
            self.assertTrue(os.path.isdir(d))
        self.assertFalse(os.path.exists(d))


if __name__ == "__main__":
    unittest.main(verbosity=1)
