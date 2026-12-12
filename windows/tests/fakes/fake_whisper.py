#!/usr/bin/env python3
"""Stand-in whisper-cli for the tests. Never transcribes anything.

Writes <-of>.json in whisper.cpp's -oj shape and logs each call (one JSON line) to
$FAKE_WHISPER_LOG, else to whisper-calls.log beside the -of output (what tests/e2e.sh's shim
does). Detection: -l auto reports $FAKE_WHISPER_DETECT (default en); a forced -l reports itself.
$FAKE_WHISPER_FAIL=1 fails every call; $FAKE_WHISPER_FAIL_LANG=<code> fails a forced <code>.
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


args = sys.argv[1:]
event("whisper")
opts = {}
i = 0
while i < len(args):
    if args[i] in ("-m", "-vm", "-f", "-l", "-of") and i + 1 < len(args):
        opts[args[i]] = args[i + 1]
        i += 2
    else:
        i += 1
of = opts.get("-of", "out")
lang = opts.get("-l", "auto")
marker = os.path.join(os.path.dirname(os.path.abspath(of)), ".transcribing")
try:
    with open(marker, encoding="utf-8") as f:
        marker_pid = f.read().strip()
except OSError:
    marker_pid = None
entry = {"argv": args, "cwd": os.getcwd(), "lang": lang, "ppid": os.getppid(),
         "marker": marker_pid, "wav_exists": os.path.exists(opts.get("-f", ""))}
log = os.environ.get("FAKE_WHISPER_LOG") or os.path.join(
    os.path.dirname(os.path.abspath(of)), "whisper-calls.log")
with open(log, "a", encoding="utf-8") as f:
    f.write(json.dumps(entry) + "\n")
if os.environ.get("FAKE_WHISPER_FAIL") == "1":
    sys.exit(1)
if lang != "auto" and lang == os.environ.get("FAKE_WHISPER_FAIL_LANG"):
    sys.exit(1)
detected = os.environ.get("FAKE_WHISPER_DETECT", "en") if lang == "auto" else lang
track = os.path.basename(of).split(".")[0]
start = {"me": 0, "them": 6000, "room": 0}.get(track, 0)
text = {"me": " Hello from my side of the call.",
        "them": " And this is the far side answering.",
        "room": " Everyone in the room says hello."}.get(track, " stub")
with open(of + ".json", "w", encoding="utf-8") as f:
    json.dump({"result": {"language": detected},
               "transcription": [{"offsets": {"from": start, "to": start + 3000},
                                  "text": text}]}, f, ensure_ascii=False)
