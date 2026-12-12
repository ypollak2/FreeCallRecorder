#!/usr/bin/env python3
"""Regenerate windows/tests/golden/ from the bash bin/callrec. Mac only.

    python3 windows/tests/make_golden.py

Runs every case in parity_cases.CASES against bash bin/callrec in a fresh temp root (temp
CALLREC_DIR/CALLREC_STATE/HOME, PATH = temp fake-tool dir + /usr/bin + /bin), normalises the
result (temp root -> <ROOT>, pids, bash interpreter noise) and writes one JSON file per case,
plus slug.json from bin/callrec's own slug() function.

ponytail: never runs `callrec start` (it would record the real microphone) and never lets
bash see ~/bin (status/fix-audio would drive the real `setout`). Re-run it whenever bin/callrec
changes; test_cli_parity's differential test fails until you do.
"""

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import helpers  # noqa: E402
import parity_cases as pc  # noqa: E402


def main():
    if not helpers.bash_available():
        sys.exit("make_golden.py needs bash and /usr/bin/python3 (run it on the Mac)")
    os.makedirs(helpers.GOLDEN, exist_ok=True)
    written = 0
    for c in pc.CASES:
        if c["needs_ffmpeg"] and not pc.ffmpeg_ok():
            sys.exit(f"{c['name']}: needs ffmpeg")
        tmp = helpers.TempRoot("callrec-golden-")
        try:
            res = pc.normalise_result(pc.run_case(c, tmp.path, use_bash=True), tmp.path)
        finally:
            tmp.cleanup()
        res = {"case": c["name"], "argv": c["argv"], **res}
        with open(pc.golden_path(c["name"]), "w", encoding="utf-8", newline="\n") as f:
            json.dump(res, f, indent=2, ensure_ascii=False, sort_keys=True)
            f.write("\n")
        written += 1
        print(f"{c['name']}: rc={res['rc']}")
    slugs = pc.slug_bash(pc.SLUG_INPUTS)
    with open(pc.golden_path("slug"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(dict(zip(pc.SLUG_INPUTS, slugs)), f, indent=2, ensure_ascii=False)
        f.write("\n")
    print(f"{written} cases + slug.json written to {helpers.GOLDEN}")


if __name__ == "__main__":
    main()
