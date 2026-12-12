#!/usr/bin/env python3
"""Run every Windows-port suite (windows/tests/test_*.py) and the five Mac unit suites
(tests/test_merge.py, test_clean_gist.py, test_analyze.py, test_render_pdf.py,
test_settings.py), print one line per suite and the totals.

    python windows/tests/run_all.py

Exit 1 on any failure or error -- and also when nothing ran at all: "0 failures" out of 0
tests proves nothing.

The Windows suites run in this process (unittest loader). The Mac suites run as their own
processes, exactly as tests/run-all.sh runs them, with PYTHONUTF8=1 so a Windows console code
page cannot turn their Hebrew test data into an encoding error.
"""

import glob
import os
import re
import subprocess
import sys
import time
import unittest

sys.dont_write_bytecode = True      # no __pycache__ left in the worktree by a test run

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
MAC_SUITES = ["test_merge.py", "test_clean_gist.py", "test_analyze.py", "test_render_pdf.py",
              "test_settings.py"]


def run_windows_suites():
    sys.path.insert(0, HERE)
    results = []
    for path in sorted(glob.glob(os.path.join(HERE, "test_*.py"))):
        name = os.path.splitext(os.path.basename(path))[0]
        suite = unittest.defaultTestLoader.loadTestsFromName(name)
        t = time.monotonic()
        r = unittest.TextTestRunner(stream=sys.stdout, verbosity=1).run(suite)
        results.append((name, r.testsRun, len(r.failures), len(r.errors), len(r.skipped),
                        time.monotonic() - t))
    return results


def parse_unittest_output(text):
    ran = re.search(r"^Ran (\d+) tests?", text, re.M)
    fails = re.search(r"failures=(\d+)", text)
    errs = re.search(r"errors=(\d+)", text)
    skips = re.search(r"skipped=(\d+)", text)
    return (int(ran.group(1)) if ran else 0, int(fails.group(1)) if fails else 0,
            int(errs.group(1)) if errs else 0, int(skips.group(1)) if skips else 0)


def run_mac_suites():
    results = []
    env = dict(os.environ, PYTHONUTF8="1")
    for name in MAC_SUITES:
        path = os.path.join(REPO, "tests", name)
        t = time.monotonic()
        p = subprocess.run([sys.executable, path], env=env, capture_output=True)
        text = (p.stdout + p.stderr).decode("utf-8", "replace")
        ran, fails, errs, skips = parse_unittest_output(text)
        if p.returncode != 0 and fails + errs == 0:
            errs = 1               # crashed before unittest could report: count it
        print(f"\n== tests/{name} (rc {p.returncode})")
        # ponytail: a failing suite prints everything -- the 4-line tail hid the traceback of
        # test_render_pdf's one error on CI (run 49010865330)
        lines = text.rstrip().splitlines()
        print("\n".join(lines if p.returncode != 0 else lines[-4:]))
        results.append(("tests/" + name, ran, fails, errs, skips, time.monotonic() - t))
    return results


def main():
    # ponytail: a Windows console/CI pipe is cp1252; one "→" in a failure message crashed the
    # runner itself (first CI run) and hid every result.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    results = run_windows_suites() + run_mac_suites()
    print("\n" + "=" * 72)
    print(f"{'suite':<34}{'ran':>6}{'fail':>6}{'err':>6}{'skip':>6}{'secs':>8}")
    for name, ran, fails, errs, skips, secs in results:
        print(f"{name:<34}{ran:>6}{fails:>6}{errs:>6}{skips:>6}{secs:>8.1f}")
    tot = [sum(r[i] for r in results) for i in range(1, 5)]
    print(f"{'TOTAL':<34}{tot[0]:>6}{tot[1]:>6}{tot[2]:>6}{tot[3]:>6}")
    if tot[0] == 0:
        print("FAILED: no tests ran")
        return 1
    if tot[1] or tot[2]:
        print(f"FAILED: {tot[1]} failures, {tot[2]} errors")
        return 1
    print(f"OK: {tot[0]} tests, {tot[0] - tot[3]} passed, {tot[3]} skipped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
