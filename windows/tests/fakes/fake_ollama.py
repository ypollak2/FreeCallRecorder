#!/usr/bin/env python3
"""Stand-in `ollama run` for the tests. Talks to no model.

Saves the prompt bytes it got on stdin to $FAKE_OLLAMA_STDIN and appends its argv (JSON) to
$FAKE_OLLAMA_LOG. Sleeps $FAKE_OLLAMA_SLEEP seconds, then prints $FAKE_OLLAMA_OUT (default: a
reasoning-model style answer with terminal codes, which clean-gist.py must reduce to one line).
"""
import json
import os
import sys
import time


def event(tool):
    """$FAKE_EVENTS: one JSON line per call, in call order, noting whether INDEX.md existed
    yet -- lets a test check the pipeline order (index before gist before analysis)."""
    path = os.environ.get("FAKE_EVENTS")
    if path:
        index = os.path.join(os.environ.get("CALLREC_DIR", ""), "INDEX.md")
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"tool": tool, "index": os.path.exists(index)}) + "\n")


data = sys.stdin.buffer.read()
event("ollama")
if os.environ.get("FAKE_OLLAMA_STDIN"):
    with open(os.environ["FAKE_OLLAMA_STDIN"], "wb") as f:
        f.write(data)
if os.environ.get("FAKE_OLLAMA_LOG"):
    with open(os.environ["FAKE_OLLAMA_LOG"], "a", encoding="utf-8") as f:
        f.write(json.dumps(sys.argv[1:]) + "\n")
if os.environ.get("FAKE_OLLAMA_SLEEP"):
    time.sleep(float(os.environ["FAKE_OLLAMA_SLEEP"]))
out = os.environ.get("FAKE_OLLAMA_OUT")
if out is None:
    out = ("\x1b[?25lThinking...\nthe user wants a summary\n...done thinking.\n\n"
           "Budget review: shipping moved to Friday, pricing revisited next month\x1b[K\n")
sys.stdout.buffer.write(out.encode("utf-8"))
sys.stdout.flush()
