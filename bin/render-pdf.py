#!/usr/bin/env python3
"""Render a call's analysis.md as a readable PDF: analysis.pdf, next to it.

    render-pdf.py <call-dir> [--lang he]

analysis.md stays the source -- it is what Claude reads. The PDF is for a person: a header
with when, how long, what kind of call and in which languages, then the analysis, laid out
for reading or printing.

ponytail: no PDF library ships with macOS's python, and pandoc/wkhtmltopdf are not here.
A Chromium-family browser printing to PDF is: offline, already installed, and it shapes
Hebrew, Arabic and Hindi correctly, which a hand-rolled PDF writer would not. The Markdown
is the narrow subset analyze-call.py's prompt produces, so a ~100-line converter covers it.
Like the gist and the analysis, every failure writes nothing rather than a broken file.
"""

import argparse
import html
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile

BROWSERS = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
)


def windows_browsers(env):
    """Where Edge, Chrome and Brave install on Windows. Edge first: it ships with Windows."""
    roots = [env.get(k) for k in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
    rels = (r"Microsoft\Edge\Application\msedge.exe",
            r"Google\Chrome\Application\chrome.exe",
            r"BraveSoftware\Brave-Browser\Application\brave.exe")
    return tuple(root + "\\" + rel for rel in rels for root in roots if root)


if os.name == "nt":
    BROWSERS = windows_browsers(os.environ)

STRINGS = os.environ.get("CALLREC_STRINGS") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "callrec-strings.json")


def load_strings():
    try:
        with open(STRINGS, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


class Labels:
    """PDF labels in the summary language. Anything missing falls back to English, then to
    the key itself -- a missing translation must never stop the PDF."""

    def __init__(self, lang="en", strings=None):
        s = load_strings() if strings is None else strings
        langs = s.get("_languages") or {}
        code = (lang or "en").lower()
        for c, n in langs.items():                       # accept a name as well as a code
            if code in (n.get("english", "").lower(), n.get("native", "").lower()):
                code = c
        self.lang = code if code in langs else "en"
        self.rtl = bool(langs.get(self.lang, {}).get("rtl"))
        self.pdf = s.get("pdf") or {}

    def _pick(self, table, fallback):
        return (table or {}).get(self.lang) or (table or {}).get("en") or fallback

    def __getitem__(self, key):
        return self._pick(self.pdf.get(key), key)

    def heading(self, text):
        return self._pick((self.pdf.get("headings") or {}).get(text), text)

    def call_type(self, kind):
        return self._pick((self.pdf.get("call_types") or {}).get(kind or ""),
                          (kind or "unclassified").title())


CSS = """
@page { size: A4; margin: 18mm 16mm; }
* { box-sizing: border-box; }
body { font: 10.5pt/1.5 -apple-system, "Helvetica Neue", Arial, sans-serif; color: #1d1d1f;
       margin: 0; }
header { border-bottom: 2px solid #1d1d1f; padding-bottom: 8px; margin-bottom: 14px; }
header h1 { font-size: 19pt; margin: 0 0 6px; }
.facts { display: flex; flex-wrap: wrap; gap: 4px 18px; font-size: 9.5pt; color: #444; }
.facts b { color: #1d1d1f; }
.gist { margin: 8px 0 0; font-style: italic; color: #333; }
h2 { font-size: 13pt; margin: 18px 0 6px; padding-bottom: 2px; border-bottom: 1px solid #ddd;
     break-after: avoid; }
h3 { font-size: 11pt; margin: 12px 0 4px; break-after: avoid; }
p, li { margin: 4px 0; }
ul, ol { margin: 4px 0; padding-inline-start: 20px; }
table { border-collapse: collapse; width: 100%; margin: 6px 0 10px; font-size: 9.5pt; }
th, td { border: 1px solid #ccc; padding: 4px 6px; vertical-align: top; text-align: start; }
th { background: #f2f2f4; }
tr { break-inside: avoid; }
code { font: 9pt Menlo, monospace; background: #f2f2f4; padding: 0 3px; border-radius: 3px; }
blockquote { margin: 6px 0; padding-inline-start: 10px; border-inline-start: 3px solid #ccc;
             color: #444; }
hr { border: 0; border-top: 1px solid #ddd; margin: 12px 0; }
footer { margin-top: 18px; font-size: 8.5pt; color: #777; border-top: 1px solid #ddd;
         padding-top: 6px; }
"""


def inline(text):
    """Escape, then apply the inline Markdown the analysis uses: code, bold, italic."""
    parts = re.split(r"((?<!`)(`+)(?!`).+?(?<!`)\2(?!`))", text)
    out = []
    skip = False
    for part in parts:
        if skip:                      # the backtick-run capture group repeats the delimiter
            skip = False
            continue
        if part and part.startswith("`") and part.endswith("`") and len(part) > 1 \
                and part.strip("`"):
            n = len(part) - len(part.lstrip("`"))
            out.append("<code>" + html.escape(part[n:-n].strip()) + "</code>")
            skip = True
            continue
        s = html.escape(part, quote=False)
        s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<em>\1</em>", s)
        s = re.sub(r"(?<![\w_])_(?!\s)(.+?)(?<!\s)_(?![\w_])", r"<em>\1</em>", s)
        out.append(s)
    return "".join(out)


def cells(row):
    """Split a table row on unescaped pipes outside code spans. `\\|` is a literal pipe."""
    row = row.strip()
    out, cur, i = [], [], 0
    while i < len(row):
        ch = row[i]
        if ch == "\\" and i + 1 < len(row) and row[i + 1] == "|":
            cur.append("|")
            i += 2
            continue
        if ch == "`":
            # A code span is a run of N backticks closed by the next run of exactly N.
            # Unclosed, the backticks are plain text -- they must not swallow the row.
            run = len(row[i:]) - len(row[i:].lstrip("`"))
            close = re.compile(r"(?<!`)" + "`" * run + r"(?!`)").search(row, i + run)
            if close:
                cur.append(row[i:close.end()])
                i = close.end()
                continue
            cur.append("`" * run)
            i += run
            continue
        if ch == "|":
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        i += 1
    out.append("".join(cur))
    if row.startswith("|"):
        out = out[1:]
    if row.endswith("|") and not row.endswith("\\|") and out:
        out = out[:-1]
    return [c.strip() for c in out]


TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
LIST_ITEM = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$")


def md_to_html(md, heading=lambda t: t):
    """The Markdown subset analysis.md uses -> HTML. dir="auto" on every text block, so a
    Hebrew or Arabic quote inside English text runs right-to-left on its own."""
    lines = md.replace("\r\n", "\n").split("\n")
    out, i, para = [], 0, []
    list_stack = []                      # [(indent, tag)]

    def flush_para():
        if para:
            out.append('<p dir="auto">' + inline(" ".join(para)) + "</p>")
            para.clear()

    def close_lists(to_indent=-1):
        while list_stack and list_stack[-1][0] > to_indent:
            out.append(f"</li></{list_stack.pop()[1]}>")

    while i < len(lines):
        line = lines[i]
        if not line.strip():
            flush_para()
            i += 1
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if m:
            flush_para(); close_lists()
            level = min(max(len(m.group(1)), 2), 4)   # the PDF header owns h1
            out.append(f'<h{level} dir="auto">{inline(heading(m.group(2).strip()))}</h{level}>')
            i += 1
            continue
        if re.match(r"^\s*(-{3,}|\*{3,}|_{3,})\s*$", line):
            flush_para(); close_lists()
            out.append("<hr>")
            i += 1
            continue
        if "|" in line and i + 1 < len(lines) and TABLE_SEP.match(lines[i + 1]):
            flush_para(); close_lists()
            head = cells(line)
            out.append("<table><thead><tr>"
                       + "".join(f'<th dir="auto">{inline(c)}</th>' for c in head)
                       + "</tr></thead><tbody>")
            i += 2
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                row = cells(lines[i])
                row += [""] * (len(head) - len(row))
                if len(row) > len(head):          # never drop a cell: fold extras into the last
                    row = row[:len(head) - 1] + [" | ".join(row[len(head) - 1:])]
                out.append("<tr>" + "".join(f'<td dir="auto">{inline(c)}</td>'
                                            for c in row[:len(head)]) + "</tr>")
                i += 1
            out.append("</tbody></table>")
            continue
        m = LIST_ITEM.match(line)
        if m:
            flush_para()
            indent = len(m.group(1).expandtabs(4))
            tag = "ol" if m.group(2)[0].isdigit() else "ul"
            if list_stack and indent < list_stack[-1][0]:
                close_lists(indent)
            if not list_stack or indent > list_stack[-1][0]:
                out.append(f"<{tag}>")
                list_stack.append((indent, tag))
            else:
                out.append("</li>")
            out.append(f'<li dir="auto">{inline(m.group(3))}')
            i += 1
            continue
        if line.startswith(">"):
            flush_para(); close_lists()
            out.append('<blockquote dir="auto">' + inline(line.lstrip("> ")) + "</blockquote>")
            i += 1
            continue
        if list_stack and line.startswith(" "):
            # continuation of the current list item
            out.append(" " + inline(line.strip()))
            i += 1
            continue
        close_lists()
        para.append(line.strip())
        i += 1
    flush_para(); close_lists()
    return "\n".join(out)


def strip_header(md):
    """analysis.md opens with its own title, call type and disclaimer above a `---` line. The
    PDF renders those as its header and footer, so drop that block -- and only that block.
    Cutting at the first `## ` instead lost a whole section when the model wrote its first
    heading as `# Primary points`."""
    if md.startswith("# "):
        m = re.search(r"(?m)^---\s*$", md)
        # only analyze-call's header block, recognisable by its call-type line -- a `---`
        # rule inside a body that happens to open with `# ` must not eat that body
        if m and "**Call type:**" in md[:m.start()]:
            return md[m.end():].lstrip("\n")
    return md


def duration(secs, t=None):
    t = t or Labels()
    if not secs:
        return t["unknown"]
    secs = int(secs)
    if secs >= 3600:
        return f"{secs // 3600}{t['hour']} {(secs % 3600) // 60:02d}{t['min']}"
    if secs >= 60:
        return f"{secs // 60} {t['min']}"
    return f"{secs} {t['sec']}"


def build_html(label, meta, md, lang="en"):
    t = Labels(lang)
    started = (meta.get("started_at") or "")[:16].replace("T", " ")
    langs = meta.get("languages") or {}
    facts = [(t["date"], started or t["unknown"]),
             (t["duration"], duration(meta.get("duration_seconds"), t)),
             (t["type"], t.call_type(meta.get("call_type"))),
             (t["language"], ", ".join(f"{k} {v}" for k, v in sorted(langs.items()))
              or t["unknown"])]
    gist = (meta.get("gist") or "").strip()
    title = meta.get("label") or label
    footer = html.escape(t["footer"]).replace(
        "{label}", f"<code>{html.escape(label)}</code>").replace(
        "transcript.txt", "<code>transcript.txt</code>")
    return f"""<!doctype html>
<html lang="{t.lang}" dir="{'rtl' if t.rtl else 'ltr'}"><head><meta charset="utf-8">
<title>{html.escape(title)}</title>
<style>{CSS}</style></head><body>
<header>
  <h1 dir="auto">{html.escape(title)}</h1>
  <div class="facts">{"".join(f"<span><b>{k}:</b> {html.escape(v)}</span>" for k, v in facts)}</div>
  {f'<p class="gist" dir="auto">{html.escape(gist)}</p>' if gist else ""}
</header>
{md_to_html(strip_header(md), t.heading)}
<footer dir="auto">{footer}</footer>
</body></html>"""


def find_browser():
    override = os.environ.get("CALLREC_PDF_BROWSER")
    if override:
        return override if os.access(override, os.X_OK) else None
    return next((b for b in BROWSERS if os.access(b, os.X_OK)), None)


def browser_profile():
    """A throwaway browser profile -- never touch the user's own."""
    if os.name == "nt" and sys.version_info >= (3, 10):
        # ponytail: Edge on Windows can still hold a file in the profile for a moment after it
        # exits; failing the cleanup would turn a good PDF into an exception.
        return tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    return tempfile.TemporaryDirectory()


def file_url(path):
    if os.name == "nt":
        # "file://" + a C:\ path is not a URL; as_uri() gives file:///C:/... escaped
        return pathlib.Path(path).as_uri()
    return "file://" + path


def print_pdf(browser, html_path, pdf_path, timeout=90):
    with browser_profile() as profile:
        try:
            subprocess.run(
                [browser, "--headless=new", "--disable-gpu", "--no-first-run",
                 "--no-default-browser-check", f"--user-data-dir={profile}",
                 "--no-pdf-header-footer", f"--print-to-pdf={pdf_path}",
                 file_url(html_path)],
                capture_output=True, timeout=timeout, check=False)
        except (OSError, subprocess.TimeoutExpired) as e:
            print(f"browser failed: {e}", file=sys.stderr)
            return False
    try:
        with open(pdf_path, "rb") as f:
            return f.read(5) == b"%PDF-"
    except OSError:
        return False


def drop_stale_pdf(pdf, apath):
    """A PDF older than analysis.md describes a summary that no longer exists. Keeping it
    would let it be opened (and announced) as current, so on any failed render it goes."""
    if os.path.exists(pdf) and os.path.getmtime(pdf) < os.path.getmtime(apath):
        os.unlink(pdf)
        print("removed the outdated analysis.pdf", file=sys.stderr)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("calldir")
    ap.add_argument("--lang", default="en",
                    help="language of the PDF labels: a code or name (default en)")
    args = ap.parse_args()
    d = os.path.abspath(args.calldir)
    apath = os.path.join(d, "analysis.md")
    if not os.path.exists(apath):
        print("no analysis.md — nothing to render", file=sys.stderr)
        return 0
    pdf = os.path.join(d, "analysis.pdf")
    browser = find_browser()
    if not browser:
        drop_stale_pdf(pdf, apath)
        print("no Chrome/Chromium/Edge/Brave found — skipping the PDF "
              "(set CALLREC_PDF_BROWSER to one)", file=sys.stderr)
        return 0
    try:
        with open(os.path.join(d, "meta.json"), encoding="utf-8") as f:
            meta = json.load(f)
    except (OSError, json.JSONDecodeError):
        meta = {}
    with open(apath, encoding="utf-8") as f:
        md = f.read()

    tmp_pdf = pdf + ".tmp"
    with tempfile.NamedTemporaryFile("w", suffix=".html", encoding="utf-8",
                                     delete=False) as f:
        # The language the analysis was actually written in (stamped by analyze-call) wins over
        # today's setting, so reprinting an old Hebrew summary still gives a Hebrew page.
        f.write(build_html(os.path.basename(d), meta, md,
                           meta.get("analysis_language") or args.lang))
        html_path = f.name
    try:
        ok = print_pdf(browser, html_path, tmp_pdf)
    finally:
        os.unlink(html_path)
    if not ok:
        if os.path.exists(tmp_pdf):
            os.unlink(tmp_pdf)
        drop_stale_pdf(pdf, apath)
        print("PDF rendering failed — leaving no PDF", file=sys.stderr)
        return 0
    os.replace(tmp_pdf, pdf)
    print(f"pdf → {pdf}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
