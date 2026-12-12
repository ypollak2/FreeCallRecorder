#!/usr/bin/env python3
"""Records that it was called, and nothing else. Tests copy it to a telling name
(render-pdf.py, analyze-call.py, notify.py, setout) and point the CLI at the copy.

Appends {"tag": <file name without extension>, "argv": [...]} to $FAKE_CALL_LOG and exits with
$FAKE_RC_<TAG> (tag upper-cased, - turned to _), default 0.
"""
import json
import os
import sys


def event(tool):
    """$FAKE_EVENTS: one JSON line per call, in call order, noting whether INDEX.md existed
    yet -- lets a test check the pipeline order (index before gist before analysis)."""
    path = os.environ.get("FAKE_EVENTS")
    if path:
        index = os.path.join(os.environ.get("CALLREC_DIR", ""), "INDEX.md")
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"tool": tool, "index": os.path.exists(index)}) + "\n")


tag = os.path.splitext(os.path.basename(sys.argv[0]))[0]
event(tag)
log = os.environ.get("FAKE_CALL_LOG")
if log:
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps({"tag": tag, "argv": sys.argv[1:]}, ensure_ascii=False) + "\n")
sys.exit(int(os.environ.get("FAKE_RC_" + tag.upper().replace("-", "_")) or 0))
