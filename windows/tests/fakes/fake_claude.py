#!/usr/bin/env python3
"""Stand-in `claude -p <prompt>` for the tests. Sends nothing anywhere.

Appends each prompt to $FAKE_CLAUDE_LOG (separated by =====). A classification prompt gets
$FAKE_CLAUDE_CLASS (default WORK); an analysis prompt gets the three common sections.
$FAKE_CLAUDE_RC makes it exit with that code.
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


sys.stdin.buffer.read()
event("claude")
prompt = sys.argv[2] if len(sys.argv) > 2 and sys.argv[1] == "-p" else ""
if os.environ.get("FAKE_CLAUDE_LOG"):
    with open(os.environ["FAKE_CLAUDE_LOG"], "a", encoding="utf-8") as f:
        f.write(prompt + "\n=====\n")
rc = int(os.environ.get("FAKE_CLAUDE_RC") or 0)
if rc:
    sys.exit(rc)
if prompt.startswith("Classify"):
    out = os.environ.get("FAKE_CLAUDE_CLASS", "WORK") + "\n"
else:
    out = ("## Primary points\n- Shipping moves to Friday [00:00:01]\n"
           "## Action items\n| Owner | Task | Deadline | Agreed? |\n|---|---|---|---|\n"
           "| Me | Send report | Thursday | Yes |\n"
           "## Sentiment\n- **Overall:** positive\n")
sys.stdout.buffer.write(out.encode("utf-8"))
