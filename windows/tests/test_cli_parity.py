#!/usr/bin/env python3
"""CLI parity: callrec_win.py must say and write what bash bin/callrec says and writes.

Two layers over the same cases (parity_cases.CASES):
  - golden: callrec_win.py vs windows/tests/golden/*.json (captured from bash by
    make_golden.py). Runs everywhere, including windows-latest, with the documented Windows
    deviations applied (PLAN.md section 6).
  - differential: bash bin/callrec and callrec_win.py side by side, each in its own temp root.
    Mac only; skipped automatically where bash bin/callrec cannot run (Windows). Never runs
    `start`; bash only ever sees PATH = temp fake-tool dir + /usr/bin + /bin.
Plus slug (extracted from bin/callrec's text, never via `start`), meta_set coercion, env
defaults, and the missing-ffmpeg refusal.
"""

import itertools
import json
import os
import re
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import helpers  # noqa: E402
import parity_cases as pc  # noqa: E402

import callrec_win  # noqa: E402


def run_win(c):
    tmp = helpers.TempRoot()
    try:
        return pc.normalise_result(pc.run_case(c, tmp.path, use_bash=False), tmp.path)
    finally:
        tmp.cleanup()


def run_bash(c):
    tmp = helpers.TempRoot()
    try:
        return pc.normalise_result(pc.run_case(c, tmp.path, use_bash=True), tmp.path)
    finally:
        tmp.cleanup()


AUDIO_LINE = re.compile(r"^(?:would drop|dropped) audio (.+)/[^/]*$")


def listdir_order_free(text):
    """prune's "(would drop|dropped) audio <call>/<file>" lines, sorted within one call.

    ponytail: bin/callrec lists a call's files with a bare os.listdir(), whose order is the
    filesystem's: APFS gave them.m4a, me.m4a, me.wav (the golden); NTFS gives name order
    (CI run 49010865330). Only that order is undefined -- the order of the calls (a sorted
    listdir) still has to match, so lines never move across a call boundary."""
    if not text:
        return text
    def call_of(line):
        m = AUDIO_LINE.match(line)
        return ("audio", m.group(1)) if m else ("other", line)
    out = []
    for (kind, _), group in itertools.groupby(text.split("\n"), key=call_of):
        out += sorted(group) if kind == "audio" else list(group)
    return "\n".join(out)


def comparable(res):
    res = dict(res, stdout=listdir_order_free(res.get("stdout")))
    return {k: res.get(k) for k in ("rc", "stdout", "stderr", "files", "tree")}


class GoldenTest(unittest.TestCase):
    """callrec_win.py against the stored bash results."""

    maxDiff = None

    def test_every_case_has_a_golden_file(self):
        missing = [c["name"] for c in pc.CASES if not os.path.exists(pc.golden_path(c["name"]))]
        self.assertEqual(missing, [], "run windows/tests/make_golden.py on the Mac")
        self.assertGreater(len(pc.CASES), 40)


def _golden_test(c):
    def test(self):
        if c["needs_ffmpeg"] and not pc.ffmpeg_ok():
            self.skipTest("needs ffmpeg")
        with open(pc.golden_path(c["name"]), encoding="utf-8") as f:
            expected = json.load(f)
        actual = run_win(c)
        if helpers.IS_NT:
            expected = pc.nt_expected(expected)
            actual = pc.nt_actual(actual)
        self.assertEqual(comparable(actual), comparable(expected))
    return test


@unittest.skipUnless(helpers.bash_available(), "bash bin/callrec cannot run here")
class DifferentialTest(unittest.TestCase):
    """bash bin/callrec and callrec_win.py, run side by side right now."""

    maxDiff = None


def _diff_test(c):
    def test(self):
        if c["needs_ffmpeg"] and not pc.ffmpeg_ok():
            self.skipTest("needs ffmpeg")
        self.assertEqual(comparable(run_win(c)), comparable(run_bash(c)))
    return test


for _c in pc.CASES:
    setattr(GoldenTest, "test_" + _c["name"], _golden_test(_c))
    setattr(DifferentialTest, "test_" + _c["name"], _diff_test(_c))


def nt_slug(want):
    """The Mac slug, with the one Windows deviation: no trailing dots (Win32 drops them)."""
    if not callrec_win.winplatform.IS_NT:
        return want
    return re.sub(r"[-.]+$", "", want)


class SlugTest(unittest.TestCase):
    def test_slug_matches_golden(self):
        with open(pc.golden_path("slug"), encoding="utf-8") as f:
            golden = json.load(f)
        self.assertGreater(len(golden), 20)
        for label, want in golden.items():
            self.assertEqual(callrec_win.slug(label), nt_slug(want), repr(label))

    @unittest.skipUnless(helpers.bash_available(), "bash bin/callrec cannot run here")
    def test_slug_differential(self):
        extra = ["Kickoff — ACME/Q3", "  leading", "trailing  ", "MiXeD_Case.v2",
                 "ﬁne ligature", "Ǆ digraph", "ÆØÅ", "-", "-x", "-E", "-ee", "x-",
                 "--older", "KK", "İİ"]
        labels = pc.SLUG_INPUTS + extra
        self.assertEqual([callrec_win.slug(x) for x in labels], pc.slug_bash(labels))

    def test_slug_extraction_finds_the_function(self):
        with open(helpers.BASH_CLI, encoding="utf-8") as f:
            self.assertRegex(f.read(), r"(?m)^slug\(\) \{.*\}$")


META_SET_PAIRS = ["label=2024", "mode=call", 'tracks={"me":"me.m4a","them":"them.m4a"}',
                  "started_at=2026-08-14T10:00:00+01:00", "started_epoch=1786694400",
                  "callrec_version=2", "gist=", "note=שלום", "flag=true", "nothing=null",
                  "bad={oops", "eq=a=b"]


class MetaSetTest(unittest.TestCase):
    """E04: values go through JSON exactly as bin/callrec's meta_set heredoc does."""

    def setUp(self):
        self.tmp = helpers.TempRoot()

    def tearDown(self):
        self.tmp.cleanup()

    def test_coercion(self):
        d = os.path.join(self.tmp.path, "c")
        os.makedirs(d)
        callrec_win.meta_set(d, *META_SET_PAIRS)
        with open(os.path.join(d, "meta.json"), encoding="utf-8") as f:
            m = json.load(f)
        self.assertEqual(m["label"], 2024)
        self.assertEqual(m["gist"], "")
        self.assertEqual(m["tracks"], {"me": "me.m4a", "them": "them.m4a"})
        self.assertIs(m["flag"], True)
        self.assertIsNone(m["nothing"])
        self.assertEqual(m["bad"], "{oops")
        self.assertEqual(m["eq"], "a=b")
        self.assertEqual(list(m)[:3], ["label", "mode", "tracks"])

    @unittest.skipUnless(helpers.bash_available(), "bash bin/callrec cannot run here")
    def test_meta_set_differential(self):
        with open(helpers.BASH_CLI, encoding="utf-8") as f:
            src = f.read()
        m = re.search(r"\"\$PY\" - \"\$d/meta.json\" \"\$@\" <<'EOF'\n(.*?)\nEOF\n", src, re.S)
        self.assertIsNotNone(m, "meta_set heredoc not found in bin/callrec")
        a = os.path.join(self.tmp.path, "bash")
        b = os.path.join(self.tmp.path, "win")
        for d in (a, b):
            os.makedirs(d)
            helpers.write_meta(d, label="x", started_epoch=5)
        subprocess.run(["/usr/bin/python3", "-c", m.group(1), os.path.join(a, "meta.json")]
                       + META_SET_PAIRS, check=True, env={"LC_ALL": "en_US.UTF-8"})
        callrec_win.meta_set(b, *META_SET_PAIRS)
        with open(os.path.join(a, "meta.json"), "rb") as fa, \
                open(os.path.join(b, "meta.json"), "rb") as fb:
            self.assertEqual(fb.read(), fa.read())


class EnvDefaultsTest(unittest.TestCase):
    """A26: defaults and overrides of the CALLREC_* variables."""

    def probe(self, env):
        code = ("import json, callrec_win as c; print(json.dumps({k: getattr(c, k) for k in "
                "('DIR','MODEL','VAD_MODEL','MAXSECS','STATEDIR','MERGE','CLEAN','ANALYZE',"
                "'RENDER_PDF','SETTINGS','PIDFILE','CURFILE','STOPFILE')}))")
        p = subprocess.run([sys.executable, "-c", code], env=env, cwd=helpers.WIN,
                           capture_output=True, check=True)
        return json.loads(p.stdout.decode("utf-8"))

    def setUp(self):
        self.tmp = helpers.TempRoot()

    def tearDown(self):
        self.tmp.cleanup()

    def test_defaults(self):
        env = helpers.base_env(self.tmp.path)
        for k in ("CALLREC_DIR", "CALLREC_STATE"):
            env.pop(k)
        v = self.probe(env)
        home = env["USERPROFILE"] if helpers.IS_NT else env["HOME"]
        self.assertEqual(v["DIR"], os.path.join(home, "Calls"))
        self.assertEqual(v["MODEL"], os.path.join(home, ".cache", "whisper",
                                                  "ggml-large-v3-turbo.bin"))
        self.assertEqual(v["VAD_MODEL"], os.path.join(home, ".cache", "whisper",
                                                      "ggml-silero-v5.1.2.bin"))
        self.assertEqual(v["MAXSECS"], "14400")
        if helpers.IS_NT:
            self.assertEqual(v["STATEDIR"], os.path.join(env["LOCALAPPDATA"],
                                                         "FreeCallRecorder", "state"))
        else:
            self.assertEqual(v["STATEDIR"], "/tmp")
        self.assertEqual(v["PIDFILE"], os.path.join(v["STATEDIR"], "callrec.pid"))
        for k, name in (("MERGE", "merge-tracks.py"), ("CLEAN", "clean-gist.py"),
                        ("ANALYZE", "analyze-call.py"), ("RENDER_PDF", "render-pdf.py"),
                        ("SETTINGS", "callrec-settings.py")):
            self.assertEqual(v[k], os.path.join(helpers.BIN, name))

    def test_overrides_and_empty_means_unset(self):
        env = helpers.base_env(self.tmp.path, extra={
            "CALLREC_MODEL": "/m.bin", "CALLREC_VAD_MODEL": "/v.bin",
            "CALLREC_MAX_SECONDS": "3", "CALLREC_MERGE": "/x/merge.py",
            "CALLREC_CLEAN": "/x/clean.py", "CALLREC_ANALYZE": "/x/an.py",
            "CALLREC_RENDER_PDF": "/x/pdf.py", "CALLREC_SETTINGS_PY": "/x/set.py"})
        v = self.probe(env)
        self.assertEqual((v["MODEL"], v["VAD_MODEL"], v["MAXSECS"]), ("/m.bin", "/v.bin", "3"))
        self.assertEqual((v["MERGE"], v["CLEAN"], v["ANALYZE"], v["RENDER_PDF"], v["SETTINGS"]),
                         ("/x/merge.py", "/x/clean.py", "/x/an.py", "/x/pdf.py", "/x/set.py"))
        self.assertEqual(v["DIR"], env["CALLREC_DIR"])
        env["CALLREC_DIR"] = ""           # bash ${CALLREC_DIR:-...}: empty is unset
        home = env["USERPROFILE"] if helpers.IS_NT else env["HOME"]
        self.assertEqual(self.probe(env)["DIR"], os.path.join(home, "Calls"))

    def test_windows_state_dir_default(self):
        saved = callrec_win.IS_NT, os.environ.get("LOCALAPPDATA")
        try:
            callrec_win.IS_NT = True
            os.environ["LOCALAPPDATA"] = os.path.join(self.tmp.path, "Local")
            self.assertEqual(callrec_win.default_state_dir(),
                             os.path.join(self.tmp.path, "Local", "FreeCallRecorder", "state"))
        finally:
            callrec_win.IS_NT = saved[0]
            if saved[1] is None:
                os.environ.pop("LOCALAPPDATA", None)
            else:
                os.environ["LOCALAPPDATA"] = saved[1]

    def test_every_documented_variable_is_read(self):
        documented = ["CALLREC_DIR", "CALLREC_MODEL", "CALLREC_VAD_MODEL", "CALLREC_MAX_SECONDS",
                      "CALLREC_STATE", "CALLREC_MERGE", "CALLREC_CLEAN", "CALLREC_ANALYZE",
                      "CALLREC_RENDER_PDF", "CALLREC_SETTINGS_PY", "CALLREC_DETACH",
                      "CALLREC_NO_GIST", "CALLREC_NO_ANALYZE", "CALLREC_NO_PDF",
                      "CALLREC_NOTIFY", "CALLREC_GIST_MODEL", "CALLREC_GIST_TIMEOUT",
                      "CALLREC_ANALYZE_TIMEOUT", "CALLREC_CALL_LANG", "CALLREC_URDU_AS_HINDI",
                      "CALLREC_ANALYSIS_LANG", "CALLREC_PDF_BROWSER", "CALLREC_STRINGS",
                      "CALLREC_LOOPBACK_DEV", "CALLREC_AUDIO_BACKEND", "CALLREC_FFMPEG",
                      "CALLREC_WHISPER_CMD", "CALLREC_OLLAMA_CMD", "CALLREC_CLAUDE_CMD",
                      "CALLREC_NOTIFY_CMD", "CALLREC_DETACHED"]
        text = ""
        for p in (helpers.CLI, os.path.join(helpers.WIN, "winplatform.py"),
                  os.path.join(helpers.WIN, "recorder.py")) + tuple(
                os.path.join(helpers.BIN, n) for n in os.listdir(helpers.BIN)
                if n.endswith(".py")):
            with open(p, encoding="utf-8") as f:
                text += f.read()
        unread = [v for v in documented if v not in text]
        self.assertEqual(unread, [])


class MissingToolTest(unittest.TestCase):
    """A04: `start` refuses without ffmpeg, before creating anything."""

    def test_missing_ffmpeg(self):
        tmp = helpers.TempRoot()
        try:
            env = helpers.base_env(tmp.path, extra={"CALLREC_AUDIO_BACKEND": "file"})
            env.pop("CALLREC_FFMPEG", None)
            os.remove(os.path.join(tmp.path, "bin", "ffmpeg")) if os.path.lexists(
                os.path.join(tmp.path, "bin", "ffmpeg")) else None
            rc, out, err = helpers.run_cli(["start", "x"], env)
            hint = "re-run install.ps1" if helpers.IS_NT else "brew install ffmpeg"
            self.assertEqual((rc, out, err), (1, "", f"ffmpeg not found — {hint}\n"))
            self.assertFalse(os.path.exists(env["CALLREC_DIR"]))
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main(verbosity=1)
