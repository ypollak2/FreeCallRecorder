#!/usr/bin/env python3
"""Unit tests for render-pdf.py: the Markdown converter and the page around it.

No browser here; the e2e suite prints a real PDF. What is under test is that the analysis
Markdown comes out as faithful, escaped HTML, and that a missing browser writes nothing.
"""

import importlib.util
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location(
    "render_pdf", os.path.join(HERE, "..", "bin", "render-pdf.py"))
rp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rp)


class MarkdownTest(unittest.TestCase):
    def test_headings_lists_and_inline(self):
        h = rp.md_to_html("## Primary points\n- **Bold** and *em* and `code`\n- second")
        self.assertIn('<h2 dir="auto">Primary points</h2>', h)
        self.assertIn("<strong>Bold</strong>", h)
        self.assertIn("<em>em</em>", h)
        self.assertIn("<code>code</code>", h)
        self.assertEqual(h.count("<li"), 2)
        self.assertEqual(h.count("<ul>"), h.count("</ul>"))

    def test_nested_list_closes_cleanly(self):
        h = rp.md_to_html("- a\n  - a1\n  - a2\n- b\n\nafter")
        self.assertEqual(h.count("<ul>"), 2)
        self.assertEqual(h.count("<ul>"), h.count("</ul>"))
        self.assertEqual(h.count("<li"), h.count("</li>"))
        self.assertTrue(h.rstrip().endswith('<p dir="auto">after</p>'))

    def test_table(self):
        md = ("| Owner | Task | Deadline | Agreed? |\n|---|---|---|---|\n"
              "| Me | Send **deck** | Thursday | Yes |\n| unassigned | Review | None |\n")
        h = rp.md_to_html(md)
        self.assertEqual(h.count("<th dir"), 4)
        self.assertEqual(h.count("<tr>"), 3)
        self.assertIn("<strong>deck</strong>", h)
        self.assertEqual(h.count("<td"), 8)            # short row padded to the header

    def test_html_in_the_analysis_is_escaped(self):
        h = rp.md_to_html("- they said <script>alert(1)</script> & left")
        self.assertNotIn("<script>", h)
        self.assertIn("&lt;script&gt;", h)
        self.assertIn("&amp;", h)

    def test_snake_case_is_not_italicised(self):
        h = rp.md_to_html("see call_type and meta_set")
        self.assertNotIn("<em>", h)

    def test_rtl_quotes_get_auto_direction(self):
        h = rp.md_to_html('- Them: "هذا عادل" [that\'s fair]\n\nMe: "אני מבין"')
        self.assertIn('<li dir="auto">', h)
        self.assertIn('<p dir="auto">', h)
        self.assertIn("هذا عادل", h)
        self.assertIn("אני מבין", h)

    def test_first_heading_at_another_level_is_not_lost(self):
        md = "# label\n\n**Call type:** WORK\n\n---\n\n# Primary points\n- kept\n## Action items\nNone."
        h = rp.md_to_html(rp.strip_header(md))
        self.assertIn("Primary points", h)
        self.assertIn("kept", h)
        self.assertNotIn("Call type", h)

    def test_body_without_the_analyze_header_is_kept_whole(self):
        self.assertEqual(rp.strip_header("## Primary points\n- x"), "## Primary points\n- x")
        body = "# Primary points\nKEPT\n---\n## Action items\nkept"
        self.assertEqual(rp.strip_header(body), body)     # a body rule is not the header

    def test_unclosed_and_double_backticks_in_tables(self):
        self.assertEqual(rp.cells("| A | `unfinished | owner |"), ["A", "`unfinished", "owner"])
        self.assertEqual(rp.cells("| A | ``a|b`` |"), ["A", "``a|b``"])
        self.assertEqual(rp.cells("| A | ends with \\| |"), ["A", "ends with |"])
        h = rp.md_to_html("| X | Y |\n|---|---|\n| A | ``a|b`` |\n")
        self.assertIn("<code>a|b</code>", h)

    def test_escaped_pipes_and_extra_cells_lose_nothing(self):
        h = rp.md_to_html("| Owner | Task |\n|---|---|\n| Dana | A \\| B |\n"
                          "| Me | `a|b` code |\n| Lee | one | two |\n")
        for needle in ("Dana", "A | B", "<code>a|b</code>", "one | two"):
            self.assertIn(needle, h)

    def test_header_is_taken_from_the_first_section(self):
        md = "# label\n\n**Call type:** WORK\n*Generated…*\n\n---\n\n## Primary points\n- x"
        self.assertTrue(rp.strip_header(md).startswith("## Primary points"))

    def test_page_carries_the_call_facts(self):
        page = rp.build_html("2026-09-14_1228-x", {
            "label": "Demo call", "started_at": "2026-09-14T12:28:00+01:00",
            "duration_seconds": 4023, "call_type": "SALES",
            "languages": {"me": "en", "them": "he"}, "gist": "Demo of the system"},
            "## Primary points\n- x")
        for needle in ("Demo call", "2026-09-14 12:28", "1h 07m", "Sales", "me en, them he",
                       "Demo of the system", "transcript.txt"):
            self.assertIn(needle, page)

    def test_missing_facts_read_unknown(self):
        page = rp.build_html("d", {}, "## Primary points\n- x")
        self.assertIn("<b>Duration:</b> unknown", page)
        self.assertIn("<b>Date:</b> unknown", page)


class MainTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        with open(os.path.join(self.d, "analysis.md"), "w", encoding="utf-8") as f:
            f.write("## Primary points\n- x\n")
        with open(os.path.join(self.d, "meta.json"), "w") as f:
            json.dump({"label": "t"}, f)
        self._env = os.environ.get("CALLREC_PDF_BROWSER")

    def tearDown(self):
        if self._env is None:
            os.environ.pop("CALLREC_PDF_BROWSER", None)
        else:
            os.environ["CALLREC_PDF_BROWSER"] = self._env

    def test_no_browser_writes_nothing(self):
        os.environ["CALLREC_PDF_BROWSER"] = "/nonexistent/browser"
        sys.argv = ["render-pdf.py", self.d]
        self.assertEqual(rp.main(), 0)
        self.assertFalse(os.path.exists(os.path.join(self.d, "analysis.pdf")))

    def test_browser_that_produces_garbage_writes_nothing(self):
        fake = os.path.join(self.d, "fake-browser")
        with open(fake, "w") as f:      # writes a non-PDF to the --print-to-pdf path
            f.write('#!/bin/bash\nfor a in "$@"; do case "$a" in --print-to-pdf=*) '
                    'echo "<html>error</html>" > "${a#--print-to-pdf=}";; esac; done\n')
        os.chmod(fake, 0o755)
        os.environ["CALLREC_PDF_BROWSER"] = fake
        sys.argv = ["render-pdf.py", self.d]
        self.assertEqual(rp.main(), 0)
        self.assertFalse(os.path.exists(os.path.join(self.d, "analysis.pdf")))
        self.assertFalse(os.path.exists(os.path.join(self.d, "analysis.pdf.tmp")))

    def test_failed_rerender_removes_an_outdated_pdf(self):
        pdf = os.path.join(self.d, "analysis.pdf")
        with open(pdf, "wb") as f:
            f.write(b"%PDF-old")
        os.utime(pdf, (1, 1))                      # older than analysis.md
        os.environ["CALLREC_PDF_BROWSER"] = "/usr/bin/false"
        sys.argv = ["render-pdf.py", self.d]
        rp.main()
        self.assertFalse(os.path.exists(pdf))

    def test_no_browser_also_removes_an_outdated_pdf(self):
        pdf = os.path.join(self.d, "analysis.pdf")
        with open(pdf, "wb") as f:
            f.write(b"%PDF-old")
        os.utime(pdf, (1, 1))
        os.environ["CALLREC_PDF_BROWSER"] = "/nonexistent/browser"
        sys.argv = ["render-pdf.py", self.d]
        rp.main()
        self.assertFalse(os.path.exists(pdf))

    def test_language_the_analysis_was_written_in_wins(self):
        captured = {}
        real = rp.print_pdf
        rp.print_pdf = lambda b, html_path, pdf, timeout=90: captured.update(
            html=open(html_path, encoding="utf-8").read()) or False
        try:
            with open(os.path.join(self.d, "meta.json"), "w") as f:
                json.dump({"label": "t", "analysis_language": "Hebrew"}, f)
            # any executable will do: print_pdf is stubbed, it never runs. sys.executable, not
            # /usr/bin/true, which does not exist on Windows (find_browser -> None, no page)
            os.environ["CALLREC_PDF_BROWSER"] = sys.executable
            sys.argv = ["render-pdf.py", self.d, "--lang", "en"]
            rp.main()
        finally:
            rp.print_pdf = real
        self.assertIn('lang="he" dir="rtl"', captured["html"])

    def test_no_analysis_writes_nothing(self):
        os.remove(os.path.join(self.d, "analysis.md"))
        sys.argv = ["render-pdf.py", self.d]
        self.assertEqual(rp.main(), 0)
        self.assertFalse(os.path.exists(os.path.join(self.d, "analysis.pdf")))


if __name__ == "__main__":
    unittest.main(verbosity=1)
