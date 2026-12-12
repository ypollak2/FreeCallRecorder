#!/usr/bin/env python3
"""Assertions for the Windows CI job (.github/workflows/windows.yml), kept in Python so they run
-- and are tested -- on the Mac too, instead of living as untestable inline PowerShell.

    python ci_checks.py install-log <log> first|again|no-login
    python ci_checks.py exists <path> | absent <path>
    python ci_checks.py transcribe --cli CMD --calls DIR [--ffmpeg PATH]
    python ci_checks.py lifecycle  --cli CMD --calls DIR [--state DIR]
    python ci_checks.py pdf        --cli CMD --calls DIR
    python ci_checks.py connect HOST PORT --expect open|blocked

--cli is the callrec command: a program path (Windows CI: the installed
%USERPROFILE%\\bin\\callrec.cmd, which is what is under test) or a JSON argv (the Mac:
`["python3", "-X", "utf8", "windows/callrec_win.py"]`).

Every check prints what it found and exits 1 on the first thing that is wrong. The whisper
checks use whatever CALLREC_MODEL / CALLREC_VAD_MODEL the environment gives (CI: the tiny
multilingual model install.ps1 -CI downloaded). Gist, analysis and toasts are always off:
nothing here may talk to ollama or claude.
"""

import argparse
import datetime
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURES = os.path.join(HERE, "fixtures")

# every section install.ps1 prints, in order (mirrors install.sh's "==> " lines)
INSTALL_SECTIONS = ["==> python", "==> dependencies", "==> whisper models", "==> cli",
                    "==> calls folder", "==> claude skill", "==> tray app"]


class CheckFailed(Exception):
    pass


def fail(msg):
    raise CheckFailed(msg)


def show(title, text):
    print(f"--- {title}")
    print(text.rstrip("\n") if text else "(empty)")
    print("---")


# --------------------------------------------------------------------------- transcript

LINE = re.compile(r"^\[(\d\d):(\d\d):(\d\d)\] (Me|Them): \S")


def check_transcript(text):
    """The merged transcript of the me/them fixtures: Me first (she speaks at 0.2 s), Them
    stamped at >= 1 s (his track opens with 2.1 s of silence -- only VAD keeps that offset;
    without it Them sorts to 00:00:00), every line labelled, times never going backwards."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        fail("transcript is empty")
    stamps = []
    for ln in lines:
        m = LINE.match(ln)
        if not m:
            fail(f"not a '[hh:mm:ss] Me:/Them: text' line: {ln!r}")
        h, mi, s, who = m.groups()
        stamps.append((int(h) * 3600 + int(mi) * 60 + int(s), who))
    speakers = [w for _, w in stamps]
    if "Me" not in speakers:
        fail("no Me: line")
    if "Them" not in speakers:
        fail("no Them: line")
    if speakers[0] != "Me":
        fail(f"first line is {speakers[0]}:, expected Me: (Me speaks at 0.2 s, Them at 2.1 s)")
    times = [t for t, _ in stamps]
    if times != sorted(times):
        fail(f"lines are not in time order: {times}")
    first_them = next(t for t, w in stamps if w == "Them")
    if first_them < 1:
        fail(f"first Them: line at {first_them} s, expected >= 1 s -- is VAD on?")
    return {"lines": len(lines), "first_them_s": first_them, "speakers": speakers}


# --------------------------------------------------------------------------- install log

def check_install_log(text, run):
    for s in INSTALL_SECTIONS:
        if s not in text:
            fail(f"section {s!r} missing from the install log")
    if "Done." not in text:
        fail("no 'Done.' -- the installer did not reach its closing help")
    # C04: no audio driver to install on Windows (WASAPI loopback is built in)
    if re.search(r"blackhole|==> audio routing", text, re.I):
        fail("the install log has an audio driver / routing step; Windows needs none")
    lines = text.splitlines()
    if run == "first":
        if not any("added to Startup" in ln or "already in Startup" in ln for ln in lines):
            fail("no Startup shortcut message")
    elif run == "again":
        need = ["CLAUDE.md exists, leaving it alone", "ggml-tiny.bin exists",
                "ggml-silero-v5.1.2.bin exists", "whisper-cli exists", "ffmpeg exists",
                "venv exists", "python packages up to date", "already in Startup",
                "already in the Start menu"]
        for n in need:
            if n not in text:
                fail(f"second run should say {n!r}")
        again = [ln for ln in lines if re.search(r"downloading|installing python|creating venv",
                                                 ln, re.I)]
        if again:
            fail(f"second run re-did work: {again}")
    elif run == "no-login":
        bad = [ln for ln in lines if "Startup" in ln and "shell:startup" not in ln]
        if bad:
            fail(f"CALLREC_NO_LOGIN_ITEM=1 but the log talks about Startup: {bad}")
    else:
        fail(f"unknown run kind {run!r}")


# --------------------------------------------------------------------------- running callrec

def callrec_env(calls, **extra):
    env = dict(os.environ)
    # no PYTHONUTF8 here: the wrapper's own -X utf8 is part of what is under test
    env.update({"CALLREC_DIR": calls, "CALLREC_NO_GIST": "1", "CALLREC_NO_ANALYZE": "1",
                "CALLREC_NOTIFY": "0"})
    env.update(extra)
    return env


def parse_cli(value):
    """A JSON argv, or one program path (no JSON quoting needed from a cmd.exe step)."""
    return json.loads(value) if value.lstrip().startswith("[") else [value]


def run_cli(cli, args, env, timeout=900):
    p = subprocess.run(cli + args, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                       timeout=timeout)
    out = p.stdout.decode("utf-8", "replace")
    err = p.stderr.decode("utf-8", "replace")
    print(f"$ callrec {' '.join(args)}  -> rc {p.returncode}")
    if out:
        show("stdout", out)
    if err:
        show("stderr", err)
    return p.returncode, out, err


def read(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def new_call_dir(calls, label):
    os.makedirs(calls, exist_ok=True)
    stamp = time.strftime("%Y-%m-%d_%H%M")
    d = os.path.join(calls, f"{stamp}-{label}")
    n = 2
    while os.path.exists(d):
        d = os.path.join(calls, f"{stamp}-{label}-{n}")
        n += 1
    os.makedirs(d)
    return d


def write_meta(calldir, label):
    # the keys and formats `callrec start` writes (PARITY A08)
    now = datetime.datetime.now().astimezone()
    meta = {"label": label, "mode": "call", "tracks": "me,them",
            "started_at": now.isoformat(timespec="seconds"),
            "started_epoch": int(now.timestamp()), "callrec_version": 2, "gist": ""}
    with open(os.path.join(calldir, "meta.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(meta, f, indent=2, ensure_ascii=False)
        f.write("\n")


def find_ffmpeg(given):
    if given:
        return given
    found = shutil.which("ffmpeg")
    if found:
        return found
    base = os.environ.get("LOCALAPPDATA")
    if base:
        p = os.path.join(base, "FreeCallRecorder", "ffmpeg", "bin", "ffmpeg.exe")
        if os.path.isfile(p):
            return p
    fail("no ffmpeg (PATH or %LOCALAPPDATA%\\FreeCallRecorder\\ffmpeg\\bin)")


def cmd_transcribe(a):
    """Real whisper on the committed fixtures, through the installed CLI."""
    cli = parse_cli(a.cli)
    ffmpeg = find_ffmpeg(a.ffmpeg)
    d = new_call_dir(a.calls, "ci-fixture")
    for track in ("me", "them"):
        # the encoder settings the recorder uses (aac 64k mono)
        p = subprocess.run([ffmpeg, "-nostdin", "-loglevel", "error", "-y",
                            "-i", os.path.join(FIXTURES, track + ".wav"),
                            "-ac", "1", "-c:a", "aac", "-b:a", "64k",
                            os.path.join(d, track + ".m4a")], stdin=subprocess.DEVNULL)
        if p.returncode != 0:
            fail(f"ffmpeg could not encode the {track} fixture (rc {p.returncode})")
    write_meta(d, "ci-fixture")
    print(f"call folder: {d}")
    rc, out, err = run_cli(cli, ["transcribe", d], callrec_env(a.calls))
    if rc != 0:
        fail(f"callrec transcribe exited {rc}")
    txt = os.path.join(d, "transcript.txt")
    if not os.path.isfile(txt):
        fail(f"no transcript.txt in {d}")
    text = read(txt)
    show("transcript.txt", text)
    info = check_transcript(text)
    index = os.path.join(a.calls, "INDEX.md")
    if not os.path.isfile(index) or "ci-fixture" not in read(index):
        fail(f"{index} does not list the call")
    meta = json.loads(read(os.path.join(d, "meta.json")))
    if meta.get("turns") != info["lines"]:
        fail(f"meta.json turns={meta.get('turns')} but the transcript has {info['lines']} lines")
    print(f"OK transcript: {info}")


def check_connect(host, port, expect, timeout=8.0):
    """One TCP connect from *this* interpreter -- run it with the python under test (the venv
    one callrec uses) to learn whether that program can reach the network. Exit 0 means the
    expectation held, so a pwsh step can treat any non-zero as failure."""
    # ponytail: a venv python.exe on Windows is a launcher that re-runs the base interpreter;
    # the socket belongs to the base one, so name both
    who = sys.executable
    base = getattr(sys, "_base_executable", who)
    if base and os.path.normcase(base) != os.path.normcase(who):
        who = f"{who} (runs {base})"
    try:
        s = socket.create_connection((host, port), timeout=timeout)
    except OSError as e:
        # WinError 10013 (WSAEACCES) is the signature of a Windows Firewall block
        code = getattr(e, "winerror", None) or e.errno
        print(f"{who}: connect {host}:{port} failed: [{code}] {e}")
        if expect == "open":
            fail(f"{host}:{port} is unreachable but should be open")
        print(f"OK blocked: {host}:{port}")
        return
    s.close()
    print(f"{who}: connect {host}:{port} succeeded")
    if expect == "blocked":
        fail(f"{host}:{port} is reachable -- the network block is not in force for this program")
    print(f"OK open: {host}:{port}")


def cmd_lifecycle(a):
    """start -> status -> stop -> transcript -> status, with the file audio backend (CI has no
    sound devices) streaming the fixtures in real time, and real whisper at the end."""
    cli = parse_cli(a.cli)
    # a given --state is kept afterwards (CI uploads it: the recorder log lives there)
    state = a.state or tempfile.mkdtemp(prefix="callrec-ci-state-")
    os.makedirs(state, exist_ok=True)
    env = callrec_env(a.calls, CALLREC_STATE=state, CALLREC_AUDIO_BACKEND="file",
                      CALLREC_FAKE_MIC=os.path.join(FIXTURES, "me.wav"),
                      CALLREC_FAKE_THEM=os.path.join(FIXTURES, "them.wav"),
                      CALLREC_DETACH="0")
    rc, out, err = run_cli(cli, ["status"], env)
    if rc != 0 or out.splitlines()[:1] != ["idle"]:
        fail("status before start should begin with 'idle'")
    rc, out, err = run_cli(cli, ["start", "ci-lifecycle"], env)
    m = re.search(r"^recording \(call\) → (.+)$", out, re.M)
    if rc != 0 or not m:
        fail("start did not print 'recording (call) → <dir>'")
    d = m.group(1).strip()
    time.sleep(1.5)
    rc, out, err = run_cli(cli, ["status"], env)
    first = out.splitlines()[0] if out else ""
    if rc != 0 or not first.startswith(f"recording → {d} (pid "):
        fail(f"status while recording should say 'recording → {d} (pid N)', got {first!r}")
    time.sleep(8.5)          # the fixtures are 8.1 s, streamed in real time
    rc, out, err = run_cli(cli, ["stop"], env)
    if rc != 0:
        fail(f"stop exited {rc}")
    if f"saved → {d}" not in out:
        fail(f"stop did not print 'saved → {d}'")
    for track in ("me.m4a", "them.m4a"):
        p = os.path.join(d, track)
        if not os.path.isfile(p) or os.path.getsize(p) <= 1024:
            fail(f"{p} missing or empty")
    txt = os.path.join(d, "transcript.txt")
    if not os.path.isfile(txt):
        fail(f"no transcript after stop with CALLREC_DETACH=0: {txt}")
    text = read(txt)
    show("transcript.txt", text)
    info = check_transcript(text)
    rc, out, err = run_cli(cli, ["status"], env)
    if rc != 0 or out.splitlines()[:1] != ["idle"]:
        fail("status after stop should begin with 'idle'")
    if not a.state:
        shutil.rmtree(state, ignore_errors=True)
    print(f"OK lifecycle: {info}")


ANALYSIS = """# CI render check

## Primary points
- The quarterly report is finished [00:00:02].
- It will be emailed tonight.

## Action items
| Owner | Task | Deadline | Agreed? |
|---|---|---|---|
| Them | Email the report | tonight | yes |

## Sentiment
Positive.
"""


def cmd_pdf(a):
    """A real browser (Edge on Windows) prints analysis.md to analysis.pdf."""
    cli = parse_cli(a.cli)
    d = new_call_dir(a.calls, "ci-pdf")
    write_meta(d, "ci-pdf")
    with open(os.path.join(d, "analysis.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write(ANALYSIS)
    rc, out, err = run_cli(cli, ["pdf", d], callrec_env(a.calls), timeout=300)
    if rc != 0:
        fail(f"callrec pdf exited {rc}")
    pdf = os.path.join(d, "analysis.pdf")
    if not os.path.isfile(pdf):
        fail(f"no {pdf}")
    with open(pdf, "rb") as f:
        head = f.read(8)
    size = os.path.getsize(pdf)
    print(f"analysis.pdf: {size} bytes, starts with {head!r}")
    if not head.startswith(b"%PDF-"):
        fail("analysis.pdf does not start with %PDF-")
    print("OK pdf")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("install-log")
    p.add_argument("log")
    p.add_argument("run", choices=["first", "again", "no-login"])
    for name in ("exists", "absent"):
        sub.add_parser(name).add_argument("path")
    p = sub.add_parser("connect")
    p.add_argument("host")
    p.add_argument("port", type=int)
    p.add_argument("--expect", required=True, choices=["open", "blocked"])
    p.add_argument("--timeout", type=float, default=8.0)
    for name in ("transcribe", "lifecycle", "pdf"):
        p = sub.add_parser(name)
        p.add_argument("--cli", required=True)
        p.add_argument("--calls", required=True)
        if name == "transcribe":
            p.add_argument("--ffmpeg")
        if name == "lifecycle":
            p.add_argument("--state")
    a = ap.parse_args(argv)
    # the CLI prints arrows and the paths may be Hebrew; a cp1252 CI log pipe must not crash us
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        if a.cmd == "install-log":
            with open(a.log, encoding="utf-8", errors="replace") as f:
                text = f.read()
            check_install_log(text, a.run)
            print(f"OK install log ({a.run}): {a.log}")
        elif a.cmd == "exists":
            if not os.path.exists(a.path):
                fail(f"missing: {a.path}")
            print(f"OK exists: {a.path}")
        elif a.cmd == "absent":
            if os.path.exists(a.path):
                fail(f"should not exist: {a.path}")
            print(f"OK absent: {a.path}")
        elif a.cmd == "transcribe":
            cmd_transcribe(a)
        elif a.cmd == "lifecycle":
            cmd_lifecycle(a)
        elif a.cmd == "pdf":
            cmd_pdf(a)
        elif a.cmd == "connect":
            check_connect(a.host, a.port, a.expect, a.timeout)
    except CheckFailed as e:
        print(f"CHECK FAILED: {e}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
