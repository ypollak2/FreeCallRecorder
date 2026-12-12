#!/usr/bin/env python3
"""callrec for Windows -- the FreeCallRecorder command line, same subcommands as bin/callrec.

Records a call (mic + system audio) and transcribes it locally. This is a line-by-line port of
the bash `bin/callrec`: same subcommands, flags, environment variables, messages, files and
exit codes. The shared Python modules in bin/ (merge-tracks, clean-gist, analyze-call,
render-pdf, callrec-settings) are run unchanged as `python -X utf8 <module>`.

What differs from the Mac, and why (see PLAN.md section 6):
  - capture is recorder.py (WASAPI mic + WASAPI loopback, Python), not ffmpeg/avfoundation;
    there is no BlackHole, no Multi-Output device and no output switching.
  - `stop` asks the recorder to finish via a flag file (no SIGINT to a detached Windows
    process); liveness is OpenProcess, never os.kill; pid reuse is guarded by an identity file.
  - install hints say install.ps1; the watch hint uses Get-Content -Wait.

Platform-neutral on purpose: with CALLREC_AUDIO_BACKEND=file it runs on POSIX too, which is
how the test suite drives it on a Mac and on CI runners without sound devices.

Environment: every CALLREC_* variable of bin/callrec means the same here, with Windows
defaults CALLREC_DIR=%USERPROFILE%\\Calls, CALLREC_STATE=%LOCALAPPDATA%\\FreeCallRecorder\\state,
models in %USERPROFILE%\\.cache\\whisper\\ (POSIX keeps ~/Calls and /tmp). Added here:
  CALLREC_FFMPEG, CALLREC_WHISPER_CMD, CALLREC_OLLAMA_CMD, CALLREC_CLAUDE_CMD
      the program to run instead of a PATH lookup: a path, or a JSON argv such as
      ["C:\\\\Python312\\\\python.exe", "fake.py"] (how the tests reach Python fakes on Windows)
  CALLREC_NOTIFY_CMD    JSON argv called with title, subtitle, body instead of the toast
  CALLREC_LOOPBACK_DEV  substring of the output device to loop back (default: the default
                        output; replaces the Mac's CALLREC_CAPTURE_DEV)
  CALLREC_AUDIO_BACKEND wasapi (Windows default) | file (tests; see recorder.py)
"""

import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import winplatform  # noqa: E402
from winplatform import IS_NT  # noqa: E402

HOME = os.path.expanduser("~")


def envd(name, default=""):
    """bash ${NAME:-default}: an empty value counts as unset."""
    v = os.environ.get(name)
    return v if v else default


def default_state_dir():
    if IS_NT:
        base = os.environ.get("LOCALAPPDATA") or os.path.join(HOME, "AppData", "Local")
        return os.path.join(base, "FreeCallRecorder", "state")
    return "/tmp"


DIR = envd("CALLREC_DIR", os.path.join(HOME, "Calls"))
MODEL = envd("CALLREC_MODEL", os.path.join(HOME, ".cache", "whisper", "ggml-large-v3-turbo.bin"))
# ponytail: VAD is NOT optional (see bin/callrec): without it whisper reports a far side that
# starts six minutes in at 00:00:00, and the two-track merge is garbage.
VAD_MODEL = envd("CALLREC_VAD_MODEL",
                 os.path.join(HOME, ".cache", "whisper", "ggml-silero-v5.1.2.bin"))
MAXSECS = envd("CALLREC_MAX_SECONDS", "14400")   # 4 h cap: a forgotten recording can't fill the disk
STATEDIR = envd("CALLREC_STATE", default_state_dir())
PIDFILE = os.path.join(STATEDIR, "callrec.pid")
CURFILE = os.path.join(STATEDIR, "callrec.current")
PREVOUT = os.path.join(STATEDIR, "callrec.prevout")
STOPFILE = os.path.join(STATEDIR, "callrec.stop")
IDFILE = os.path.join(STATEDIR, "callrec.recorder.json")
STATSFILE = os.path.join(STATEDIR, "callrec.stats.json")
RECLOG = os.path.join(STATEDIR, "callrec.recorder.log")


def module(env_name, filename):
    """A shared bin/ module: the env override, else next to us (installed), else ../bin (repo)."""
    v = envd(env_name)
    if v:
        return v
    beside = os.path.join(HERE, filename)
    if os.path.exists(beside):
        return beside
    return os.path.normpath(os.path.join(HERE, "..", "bin", filename))


MERGE = module("CALLREC_MERGE", "merge-tracks.py")
CLEAN = module("CALLREC_CLEAN", "clean-gist.py")
ANALYZE = module("CALLREC_ANALYZE", "analyze-call.py")
RENDER_PDF = module("CALLREC_RENDER_PDF", "render-pdf.py")
SETTINGS = module("CALLREC_SETTINGS_PY", "callrec-settings.py")
RECORDER = os.path.join(HERE, "recorder.py")
SELF = os.path.abspath(__file__)
# ponytail: -X utf8, always. The shared modules print → and —, and a Windows pipe defaults to
# cp1252, where that is a UnicodeEncodeError that kills the transcript step.
PY = [sys.executable, "-X", "utf8"]

CAPTURE_DEV = envd("CALLREC_CAPTURE_DEV", "Call Capture")   # the Mac's Multi-Output device


def fix_path():
    # ponytail: the tray starts us with whatever environment Explorer had, which usually
    # lacks ~/.local/bin (claude) and our own tool dirs -- on the Mac that silently skipped
    # every app-started analysis (a69efb8). Fix PATH once, for us and every child. Done in
    # main(), not at import, so importing this module (the tests do) changes nothing.
    os.environ["PATH"] = winplatform.augmented_path(
        os.environ.get("PATH", ""), HOME, os.environ.get("LOCALAPPDATA"))


class Die(SystemExit):
    pass


def die(msg, code=1):
    print(msg, file=sys.stderr, flush=True)
    raise Die(code)


def out(msg="", **kw):
    print(msg, flush=True, **kw)


def err(msg):
    print(msg, file=sys.stderr, flush=True)


def install_hint(mac):
    return "re-run install.ps1" if IS_NT else mac


def flush_std():
    # ponytail: under pythonw (the tray) sys.stdout/stderr can be None; print() tolerates
    # that, a bare .flush() does not
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.flush()


def call(argv, **kw):
    """Run a child with our stdout/stderr (as bash does), no console window on Windows.
    A program that cannot be started is exit 127, like bash's "command not found"."""
    flush_std()
    try:
        return winplatform.run(argv, **kw).returncode
    except OSError as e:
        err(f"{argv[0]}: {e.strerror or e}")
        return 127


def capture(argv, default):
    """bash "$(cmd 2>/dev/null || echo default)": stdout, trailing newlines stripped."""
    try:
        p = winplatform.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL)
        # ponytail: the shared modules print through Python text mode, which is CRLF on
        # Windows; bash's $(...) never sees a \r on the Mac, so drop it here ("English\r" once
        # reached the analysis prompt).
        text = p.stdout.decode("utf-8", "replace").replace("\r\n", "\n")
        if p.returncode != 0:
            text += default + "\n"
    except OSError:
        text = default + "\n"
    return text.rstrip("\n")


def read_text(path):
    """bash "$(cat file 2>/dev/null)": None when unreadable, trailing newlines stripped."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().rstrip("\n")
    except OSError:
        return None


def write_line(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(f"{text}\n")


def rm_f(*paths):
    for p in paths:
        try:
            os.remove(p)
        except FileNotFoundError:
            pass
        except IsADirectoryError:
            pass


def size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def now_iso():
    """date -Iseconds"""
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def slug(text):
    """bin/callrec's slug(): echo "$1" | tr '[:upper:] ' '[:lower:]-' | tr -cd 'a-z0-9._-'
    | sed -E 's/^-+|-+$//g' -- including its quirks, so a label makes the same folder name on
    both platforms (in a UTF-8 locale, which is what a real Mac session has)."""
    if re.fullmatch(r"-[neE]+", text):
        return ""                       # bash's echo takes these as its own options
    chars = []
    for c in text:
        if c == " ":
            chars.append("-")
        elif "A" <= c <= "Z":
            chars.append(c.lower())
        elif c.isupper():
            low = c.lower()
            # towlower maps a handful of non-ASCII capitals onto ASCII: KELVIN SIGN -> k,
            # DOTTED CAPITAL I -> i (Python lowercases that one to two characters)
            if low[:1] and "a" <= low[0] <= "z":
                chars.append(low[0])
        elif c in "abcdefghijklmnopqrstuvwxyz0123456789._-":
            chars.append(c)
    out = re.sub(r"^-+|-+$", "", "".join(chars))
    if winplatform.IS_NT:
        # ponytail: Win32 silently drops trailing dots from a folder name, so "q3." would
        # make folder "..._q3" while meta and tool arguments still said "..._q3." (PLAN §6)
        out = re.sub(r"[-.]+$", "", out)
    return out


def meta_set(calldir, *pairs):
    """meta_set <call-dir> key=value ...: each value goes through JSON, as in bin/callrec
    (gist=42 stores the number 42, gist= stores "")."""
    path = os.path.join(calldir, "meta.json")
    meta = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            meta = json.load(f)
    for p in pairs:
        k, _, v = p.partition("=")
        try:
            meta[k] = json.loads(v)
        except ValueError:
            meta[k] = v
    winplatform.atomic_write(path, json.dumps(meta, indent=2, ensure_ascii=False) + "\n")


def tool(name, override):
    return winplatform.find_tool(name, override)


# --------------------------------------------------------------------------- recorder state

def recorder_pid():
    text = read_text(PIDFILE)
    if text is None:
        return None, None
    try:
        return int(text.strip()), text
    except ValueError:
        return None, text


def recorder_running():
    """Is callrec.pid OUR live recorder? (pid alive AND same process as when we started it)"""
    pid, _ = recorder_pid()
    return pid is not None and winplatform.identity_matches(IDFILE, pid)


def restore_output():
    # Windows never switches the output device, so there is nothing to restore; a prevout
    # left by the Mac CLI on a shared state dir is consumed exactly as bin/callrec would.
    rm_f(PREVOUT)


def read_stats(calldir):
    try:
        with open(STATSFILE, encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(st, dict) or os.path.normcase(os.path.abspath(str(st.get("dir")))) != \
            os.path.normcase(os.path.abspath(calldir)):
        return None
    return st


def track_has_audio(path, track, stats):
    """A track has audio iff the file is over 1024 bytes AND (when the recorder's stats are
    there) the device delivered at least one real frame -- padding alone is not audio."""
    if size(path) <= 1024:
        return False
    if stats is None:
        return True
    t = (stats.get("tracks") or {}).get(track)
    if not isinstance(t, dict):
        return True
    return (t.get("real_frames") or 0) > 0


def capture_warnings(stats):
    if not stats:
        return []
    tracks = stats.get("tracks") or {}
    warn = []
    them = tracks.get("them")
    if isinstance(them, dict) and not them.get("real_frames"):
        warn.append("nothing was heard from the other side (them.m4a is silence) — was the "
                    "call playing on another output device? set CALLREC_LOOPBACK_DEV")
    if stats.get("mic_all_zero"):
        warn.append("the microphone recorded only silence — is it muted, or is "
                    "\"Let desktop apps access your microphone\" off in Privacy settings?")
    return warn


# --------------------------------------------------------------------------- subcommands

def cmd_start(args):
    mode = "call"
    if args and args[0] in ("-r", "--room"):
        mode = "room"
        args = args[1:]
    if recorder_running():
        die(f"already recording: {read_text(CURFILE) or ''}")
    # stale pidfile from a crash, and a stop flag a crashed stop left behind
    rm_f(PIDFILE, CURFILE, IDFILE, STOPFILE, STATSFILE)
    ffmpeg = tool("ffmpeg", "CALLREC_FFMPEG")
    if not ffmpeg:
        die("ffmpeg not found — " + install_hint("brew install ffmpeg"))

    label = slug(args[0] if args and args[0] else "call") or "call"
    calldir = os.path.join(DIR, time.strftime("%Y-%m-%d_%H%M") + "-" + label)
    # ponytail: two calls in the same minute with the same label would otherwise collide
    n, base = 2, calldir
    while os.path.exists(calldir):
        calldir = f"{base}-{n}"
        n += 1
    os.makedirs(calldir, exist_ok=True)

    probe = probe_devices(mode)
    if not probe.get("mic"):
        try:
            os.rmdir(calldir)
        except OSError:
            pass
        if probe.get("error"):
            err(f"audio backend unavailable: {probe['error']}")
        die("no microphone found")
    if mode == "call" and not probe.get("loopback"):
        try:
            os.rmdir(calldir)
        except OSError:
            pass
        err("No loopback device — the other side of the call would not be recorded.")
        err("  fix:  " + LOOPBACK_FIX)
        err(f"  or:   callrec start -r {label}   (in-person / mic-only, on purpose)")
        raise Die(1)

    os.makedirs(STATEDIR, exist_ok=True)
    env = dict(os.environ, CALLREC_FFMPEG=json.dumps(ffmpeg))
    # ponytail: ONE recorder process for both tracks, never two -- one clock, so
    # merge-tracks.py can trust the offsets (bin/callrec: one ffmpeg, two outputs).
    proc = winplatform.spawn_detached(
        PY + [RECORDER, "--mode", mode, "--dir", calldir, "--state", STATEDIR,
              "--max-seconds", MAXSECS], RECLOG, env=env)
    write_line(PIDFILE, proc.pid)
    winplatform.write_identity(IDFILE, proc.pid, dir=calldir)
    tracks = '{"room":"room.m4a"}' if mode == "room" else '{"me":"me.m4a","them":"them.m4a"}'

    write_line(CURFILE, calldir)
    meta_set(calldir, f"label={label}", f"mode={mode}", f"tracks={tracks}",
             f"started_at={now_iso()}", f"started_epoch={int(time.time())}",
             "callrec_version=2", "gist=")
    out(f"recording ({mode}) → {calldir}")
    return 0


LOOPBACK_FIX = "pick an output device in Settings → System → Sound (or set CALLREC_LOOPBACK_DEV)"


def loopback_check():
    """status's word for the loopback `start` would record: ("ok", device) / ("missing", None)
    / ("unknown", None) when it cannot be probed (no PyAudioWPatch, PortAudio error, timeout)."""
    probe = probe_devices("call", timeout=15)
    if probe.get("loopback"):
        return "ok", probe["loopback"]
    if probe.get("error") or "loopback" not in probe:
        return "unknown", None
    return "missing", None


def probe_devices(mode, timeout=60):
    try:
        p = winplatform.run(PY + [RECORDER, "--probe", "--mode", mode],
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
        res = json.loads(p.stdout.decode("utf-8", "replace") or "{}")
        return res if isinstance(res, dict) else {}
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        return {"error": repr(e)}


def cmd_stop(args):
    if not os.path.exists(PIDFILE):
        restore_output()
        die("not recording")
    pid, _ = recorder_pid()
    if recorder_running():
        # ponytail: the recorder closes its encoders' stdin and ffmpeg writes the mp4 moov
        # atom; killing harder truncates. A flag file, because a detached Windows process
        # cannot be sent Ctrl-C.
        os.makedirs(STATEDIR, exist_ok=True)
        write_line(STOPFILE, "stop")
        # ponytail: <=10 s by the clock (PARITY A10), not 100 iterations -- an identity check
        # costs a `ps` on POSIX, which made a counted loop last ~20 s
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if not winplatform.identity_matches(IDFILE, pid):
                break
            time.sleep(0.1)
        if winplatform.identity_matches(IDFILE, pid):
            winplatform.kill_tree(pid)
    calldir = read_text(CURFILE) or ""
    stats = read_stats(calldir) if calldir else None
    rm_f(PIDFILE, CURFILE, IDFILE, STOPFILE, STATSFILE)
    restore_output()
    if not calldir or not os.path.isdir(calldir):
        die("no current recording directory")
    try:
        with open(os.path.join(calldir, "meta.json"), encoding="utf-8") as f:
            start = int(json.load(f).get("started_epoch", 0))
    except (OSError, ValueError, TypeError, AttributeError):
        start = 0
    meta_set(calldir, f"ended_at={now_iso()}", f"duration_seconds={int(time.time()) - start}")
    # ponytail: a double-click gives a header-only m4a. Recognise the mis-click and clean up --
    # but only ever the files we just created, and only when none of them has audio.
    has_audio = any(track_has_audio(os.path.join(calldir, t + ".m4a"), t, stats)
                    for t in ("me", "them", "room")
                    if os.path.isfile(os.path.join(calldir, t + ".m4a")))
    if not has_audio:
        # bash's "$CALLDIR"/* does not match dotfiles
        stray = any(not n.startswith(".") and n not in ("me.m4a", "them.m4a", "room.m4a",
                                                         "meta.json")
                    for n in os.listdir(calldir))
        if not stray:
            shutil.rmtree(calldir)
            out("no audio recorded (stopped immediately?) — nothing saved")
            return 0
        err(f"no audio recorded, but {calldir} has other files — leaving it alone")
        return 0

    out(f"saved → {calldir}")
    warnings = capture_warnings(stats)
    for w in warnings:
        err(f"  ⚠ {w}")
    env = dict(os.environ)
    if warnings:
        env["CALLREC_CAPTURE_WARNING"] = warnings[0].split(" — ")[0]
    # ponytail: transcription is minutes of whisper; `stop` must return at once so the tray
    # is free for the next call. CALLREC_DETACH=0 keeps it synchronous (tests).
    if envd("CALLREC_DETACH", "1") == "1":
        env["CALLREC_DETACHED"] = "1"
        proc = winplatform.spawn_detached(PY + [SELF, "transcribe", calldir],
                                          os.path.join(calldir, "transcribe.log"), env=env)
        # ponytail: stamp the marker HERE, not in the child -- anything that looks straight
        # after stop (tray badge, tests) must already see the job.
        write_line(os.path.join(calldir, ".transcribing"), proc.pid)
        out(f"transcribing in the background → {os.path.join(calldir, 'transcript.txt')}")
        log = os.path.join(calldir, "transcribe.log")
        out(f"  (watch: Get-Content -Wait {log})" if IS_NT else f"  (watch: tail -f {log})")
        return 0
    os.environ.update(env)
    return cmd_transcribe([calldir])


def cmd_transcribe(args):
    if not args or not args[0]:
        die("usage: callrec transcribe <call-dir>")
    calldir = args[0]
    if not os.path.isdir(calldir):
        die(f"not a call directory: {calldir}")
    whisper = tool("whisper-cli", "CALLREC_WHISPER_CMD")
    if not whisper:
        die("whisper-cli not found — " + install_hint("brew install whisper-cpp"))
    if not os.path.isfile(MODEL):
        die(f"model not found: {MODEL}")
    if not os.path.isfile(VAD_MODEL):
        die(f"VAD model not found: {VAD_MODEL} — "
            + ("re-run install.ps1" if IS_NT else "re-run install.sh"))

    # ponytail: a marker holding our pid, so `status` (and the tray) can tell a live job from
    # one killed by a reboot. Removed on every exit path.
    marker = os.path.join(calldir, ".transcribing")
    write_line(marker, os.getpid())
    install_term_handler()
    try:
        return transcribe(calldir, whisper)
    finally:
        rm_f(marker)


def install_term_handler():
    import signal

    def on_term(signum, frame):
        raise SystemExit(128 + signum)

    for sig in ("SIGTERM", "SIGINT", "SIGHUP"):
        if hasattr(signal, sig):
            try:
                signal.signal(getattr(signal, sig), on_term)
            except (ValueError, OSError):
                pass


def transcribe(calldir, whisper):
    call_lang = envd("CALLREC_CALL_LANG") or capture(PY + [SETTINGS, "call-language-code"],
                                                      "auto")
    ffmpeg = tool("ffmpeg", "CALLREC_FFMPEG") or ["ffmpeg"]
    # absolute: whisper runs with cwd = the call folder. ponytail: whisper-cli takes a narrow
    # (code-page) argv on Windows, so a model under a non-ASCII %USERPROFILE% would not open;
    # short_path() hands it the 8.3 alias of such a path (unchanged everywhere else).
    model = winplatform.short_path(os.path.abspath(MODEL))
    vad = winplatform.short_path(os.path.abspath(VAD_MODEL))
    quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                 stderr=subprocess.DEVNULL, cwd=calldir)
    tracks = []
    for track in ("me", "them", "room"):
        audio = os.path.join(calldir, track + ".m4a")
        if not os.path.isfile(audio):
            continue
        # skip empty/aborted tracks rather than feeding whisper 0 bytes
        if size(audio) <= 1024:
            err(f"skip {track}.m4a (empty)")
            continue
        wav = track + ".wav"
        # ponytail: relative names with cwd = the call folder. whisper.cpp on Windows opens
        # files with the narrow C API, so a non-ASCII user or folder name in an absolute
        # path would be unreadable to it.
        rc = call(ffmpeg + ["-nostdin", "-loglevel", "error", "-y", "-i", track + ".m4a",
                            "-ar", "16000", "-ac", "1", wav], stdin=subprocess.DEVNULL,
                  cwd=calldir)
        if rc != 0:
            raise Die(rc)
        # -oj (JSON with offsets), NOT -otxt: plain text has no timestamps to merge on
        rc = call(whisper + ["-m", model, "--vad", "-vm", vad, "-f", wav,
                             "-l", "auto", "-oj", "-of", track], **quiet)
        if rc != 0:
            die(f"whisper-cli failed on {track}")
        # ponytail: two cases where whisper's own language detection is overruled by a redo
        # into a side file -- a failed redo keeps the first pass (see bin/callrec).
        detected = ""
        try:
            with open(os.path.join(calldir, track + ".json"), encoding="utf-8",
                      errors="replace") as f:
                detected = (json.load(f).get("result") or {}).get("language", "")
            detected = "" if detected is None else str(detected)
        except (OSError, ValueError, AttributeError):
            detected = ""
        redo = ""
        if call_lang != "auto":
            if detected and detected != "en" and detected != call_lang:
                redo = call_lang
        elif envd("CALLREC_URDU_AS_HINDI", "1") == "1" and detected == "ur":
            redo = "hi"
        if redo:
            err(f"{track} detected as {detected} — redoing it as {redo}")
            side = os.path.join(calldir, f"{track}.{redo}.json")
            rc = call(whisper + ["-m", model, "--vad", "-vm", vad, "-f", wav,
                                 "-l", redo, "-oj", "-of", f"{track}.{redo}"], **quiet)
            if rc == 0 and size(side) > 0:
                winplatform.replace_retry(side, os.path.join(calldir, track + ".json"))
            else:
                rm_f(side)
                err(f"redo as {redo} failed on {track} — keeping the {detected} transcript")
        rm_f(os.path.join(calldir, wav))
        tracks.append(f"{track}={os.path.join(calldir, track + '.json')}")
    if not tracks:
        die(f"nothing to transcribe in {calldir}")

    transcript = os.path.join(calldir, "transcript.txt")
    rc = call(PY + [MERGE, "--out", transcript, "--meta", os.path.join(calldir, "meta.json")]
              + tracks)
    if rc != 0:
        raise Die(rc)
    out(f"transcript → {transcript}")
    # ponytail: index FIRST -- instant, and it is what makes the call findable; the gist talks
    # to a local LLM that may still be loading weights.
    index(quiet=True)
    out(f"indexed → {os.path.join(DIR, 'INDEX.md')}")
    if envd("CALLREC_NO_GIST", "0") != "1":
        allowed_to_fail(cmd_gist, [calldir])
    # ponytail: analysis LAST and allowed to fail: slowest, needs the network, and the
    # transcript is already safe and indexed. Never runs in the tests (CALLREC_NO_ANALYZE=1).
    if envd("CALLREC_NO_ANALYZE", "0") != "1":
        allowed_to_fail(cmd_analyze, [calldir])

    # when this ran detached nobody is watching the terminal, so say so out loud
    if envd("CALLREC_DETACHED", "0") == "1" and envd("CALLREC_NOTIFY", "1") == "1":
        notify_done(calldir)
    return 0


def allowed_to_fail(fn, args):
    """bash `"$0" sub ... || true`."""
    try:
        fn(args)
    except SystemExit:
        pass
    except Exception as e:                  # noqa: a gist or analysis bug must not cost the call
        err(f"{fn.__name__[4:]} failed: {e!r}")


def notify_done(calldir):
    label = os.path.basename(calldir)
    try:
        with open(os.path.join(calldir, "transcript.txt"), encoding="utf-8",
                  errors="replace") as f:
            turns = sum(1 for line in f if line.rstrip("\n"))
    except OSError:
        turns = 0
    md = os.path.join(calldir, "analysis.md")
    pdf = os.path.join(calldir, "analysis.pdf")
    key = "notif_transcript_ready"
    if os.path.exists(pdf) and not (os.path.exists(md)
                                    and os.path.getmtime(md) > os.path.getmtime(pdf)):
        key = "notif_pdf_ready"
    strip = lambda s: s.replace('"', "").replace("\\", "")
    title = strip(capture(PY + [SETTINGS, "ui", key], ""))
    body = strip(capture(PY + [SETTINGS, "ui", "notif_body", f"n={turns}"], ""))
    title = title or "Transcript ready"
    body = body or f"{turns} turns"
    warning = envd("CALLREC_CAPTURE_WARNING")
    if warning:
        body = f"⚠ {warning} · {body}"
    winplatform.notify(title, label, body)


def cmd_gist(args):
    # One line of "what was this call about", for INDEX.md. ponytail: a LOCAL ollama model --
    # nothing leaves the machine -- and every failure writes an EMPTY gist, never a guess.
    if not args or not args[0]:
        die("usage: callrec gist <call-dir>")
    calldir = args[0]
    txt = os.path.join(calldir, "transcript.txt")
    if not (os.path.isfile(txt) and size(txt) > 0):
        err("no transcript to summarise")
        return 0
    ollama = tool("ollama", "CALLREC_OLLAMA_CMD")
    if not ollama:
        err("ollama not installed — leaving gist empty")
        return 0
    model = envd("CALLREC_GIST_MODEL", "qwen3.5:latest")
    lang = capture(PY + [SETTINGS, "summary-name"], "English") or "English"
    with open(txt, "rb") as f:
        head = f.read(12000)               # head -c 12000: BYTES, as bin/callrec
    # "$(head -c 12000 ...)" drops trailing newlines and NUL bytes
    head = head.replace(b"\x00", b"").rstrip(b"\n")
    prompt = (f"Summarise this call transcript in ONE line of at most 15 words, written in "
              f"{lang}. State the topic and any decision. No preamble, no quotes, no markdown. "
              f"Transcript:\n\n").encode("utf-8") + head
    timeout = int(envd("CALLREC_GIST_TIMEOUT", "90"))
    # ponytail: reasoning models otherwise print "Thinking..." first; ask ollama to hide it,
    # and clean-gist.py filters it anyway for models that ignore the flags.
    with tempfile.TemporaryFile() as pin, tempfile.TemporaryFile() as pout:
        pin.write(prompt)
        pin.seek(0)
        try:
            proc = winplatform.popen(ollama + ["run", "--think=false", "--hidethinking",
                                               "--nowordwrap", model],
                                     stdin=pin, stdout=pout, stderr=subprocess.DEVNULL)
        except OSError:
            proc = None        # as bash: a background job that fails leaves no output
        # ponytail: hard deadline -- the first call after a reboot loads GBs of weights
        try:
            if proc:
                proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            winplatform.terminate(proc)
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                if IS_NT:
                    winplatform.kill_tree(proc.pid)
                else:
                    proc.kill()
                proc.wait()
            err(f"gist timed out after {timeout}s — leaving it empty")
        pout.seek(0)
        raw = pout.read()
    p = winplatform.run(PY + [CLEAN], input=raw, stdout=subprocess.PIPE)
    if p.returncode != 0:
        raise Die(p.returncode)
    g = p.stdout.decode("utf-8", "replace").replace("\r\n", "\n").rstrip("\n")
    meta_set(calldir, f"gist={g}")
    if g:
        out(f"gist → {g}")
    else:
        err("gist empty (model gave nothing usable)")
    index(quiet=True)
    return 0


def cmd_analyze(args):
    # ponytail: the ONE part of callrec that sends call content off this machine. Last in the
    # pipeline, always optional, never blocks the transcript.
    if not args or not args[0]:
        die("usage: callrec analyze <call-dir> [--force] [--include-personal]")
    calldir, extra = args[0], args[1:]
    if not os.path.isdir(calldir):
        die(f"not a call directory: {calldir}")
    claude = winplatform.find_claude()
    if not claude:
        err("claude CLI not found — skipping analysis")
        return 0
    lang = capture(PY + [SETTINGS, "summary-name"], "English") or "English"
    argv = PY + [ANALYZE, calldir, "--lang", lang]
    if envd("CALLREC_ANALYZE_TIMEOUT"):
        argv += ["--timeout", envd("CALLREC_ANALYZE_TIMEOUT")]
    rc = call(argv + extra, env=dict(os.environ, CALLREC_CLAUDE_CMD=json.dumps(claude)))
    if rc != 0:
        raise Die(rc)
    if envd("CALLREC_NO_PDF", "0") != "1":
        allowed_to_fail(cmd_pdf, [calldir])
    index(quiet=True)
    return 0


def cmd_pdf(args):
    if not args or not args[0]:
        die("usage: callrec pdf <call-dir>")
    calldir = args[0]
    if not os.path.isdir(calldir):
        die(f"not a call directory: {calldir}")
    lang = capture(PY + [SETTINGS, "summary-code"], "en")
    rc = call(PY + [RENDER_PDF, calldir, "--lang", lang])
    if rc != 0:
        raise Die(rc)
    return 0


def cmd_settings(args):
    key = args[0] if args else ""
    if key == "":
        return call(PY + [SETTINGS, "show"])
    if key in ("summary-language", "interface-language", "call-language"):
        if len(args) < 2 or not args[1]:
            die(f"usage: callrec settings {key} <language>")
        return call(PY + [SETTINGS, "set", key, args[1]])
    die("usage: callrec settings [summary-language|interface-language|call-language <language>]")


def index(quiet=False):
    """Rebuild INDEX.md from every meta.json -- byte-identical to bin/callrec's."""
    root = DIR
    rows = []
    for name in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        d = os.path.join(root, name)
        meta_path = os.path.join(d, "meta.json")
        if not os.path.isdir(d) or not os.path.exists(meta_path):
            continue
        try:
            with open(meta_path, encoding="utf-8") as f:
                m = json.load(f)
        except (json.JSONDecodeError, OSError):
            continue
        started = (m.get("started_at") or "")[:16].replace("T", " ")
        secs = m.get("duration_seconds") or 0
        if secs >= 3600:
            dur = f"{secs // 3600}h{(secs % 3600) // 60:02d}m"
        elif secs >= 60:
            dur = f"{secs // 60}m"
        else:
            dur = f"{secs}s"   # a 13-second test call reading "0m" is just confusing
        label = m.get("label") or name
        mode = m.get("mode") or "call"
        gist = (m.get("gist") or "").strip() or "_no summary_"
        link = f"{name}/transcript.txt"
        kind = (m.get("call_type") or "").strip()
        extra = f" · {kind.lower()}" if kind else ""
        if os.path.exists(os.path.join(d, "analysis.md")):
            extra += f" · [analysis]({name}/analysis.md)"
        rows.append(f"- `{started}` · {dur} · [{label}]({link}) · {mode}{extra} · {gist}")
    lines = ["# Call index", "",
             f"{len(rows)} call(s). Newest last. Rebuild with `callrec index`.",
             "See CLAUDE.md in this folder for the file layout.", ""] + rows + [""]
    os.makedirs(root, exist_ok=True)
    with open(os.path.join(root, "INDEX.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines))
    if not quiet:
        out(f"{len(rows)} call(s) indexed")
    return 0


def cmd_index(args):
    return index()


def cmd_status(args):
    if recorder_running():
        raw = recorder_pid()[1]
        cur = read_text(CURFILE)
        out(f"recording → {'?' if cur is None else cur} (pid {raw})")
    elif os.path.exists(PIDFILE):
        out("STALE pidfile: recorder died. run: callrec fix-audio")
    else:
        out("idle")
    # background transcriptions, with stale markers (killed by a reboot) swept as we go
    pend = 0
    names = sorted(os.listdir(DIR)) if os.path.isdir(DIR) else []
    for name in names:
        if name.startswith("."):
            continue
        d = os.path.join(DIR, name)
        m = os.path.join(d, ".transcribing")
        if not os.path.isfile(m):
            continue
        p = read_text(m) or ""
        if re.fullmatch(r"[0-9]+", p) and winplatform.pid_alive(int(p)):
            pend += 1
            out(f"transcribing → {name} (pid {p})")
        else:
            rm_f(m)
            out(f"stalled transcription → {name} — re-run: callrec transcribe {d}")
    if pend > 0:
        out(f"{pend} transcription(s) running in the background")
    if IS_NT:
        # No output switching on Windows, so "stuck output" cannot happen; what can go wrong
        # is that there is no output to loop back at all.
        name = winplatform.default_output_name()
        # ponytail: the tray polls status every 5 s and never shows this line, so it sets
        # CALLREC_STATUS_PROBE=0 -- a PortAudio probe in a fresh process each time is not cheap.
        if envd("CALLREC_STATUS_PROBE", "1") == "0":
            out(f"output device → {name}")
        else:
            word, dev = loopback_check()
            out(f"output device → {name} (loopback {word}{': ' + dev if dev else ''})")
            if word == "missing":
                out("  ⚠ no loopback device — the other side of a call would not be recorded. "
                    "fix: " + LOOPBACK_FIX)
    elif shutil.which("setout"):
        dev = winplatform.default_output_name()
        out(f"output device → {dev}")
        if dev == CAPTURE_DEV and not os.path.exists(PIDFILE):
            out(f"  ⚠ output is stuck on '{CAPTURE_DEV}' (volume keys will be dead). "
                "run: callrec fix-audio")
    return 0


def cmd_fix_audio(args):
    # The recovery path: clear the state files a dead recorder left behind. A LIVE recorder
    # that is provably ours is a call in progress, never an orphan: the detached recorder
    # outlives a crashed tray or terminal and `callrec stop` still finishes it. Killing it
    # here left both m4a files without a moov atom (unplayable) and no transcript, so it and
    # its state files are left alone (bin/callrec's fix-audio never kills anything either).
    live = recorder_running()
    if live:
        cur = read_text(CURFILE)
        out(f"still recording → {'?' if cur is None else cur} (pid {recorder_pid()[1]}) "
            "— left running. to end it: callrec stop")
    else:
        rm_f(PIDFILE, CURFILE, IDFILE, STOPFILE)
    restore_output()
    if IS_NT:
        name = winplatform.default_output_name()
    else:
        name = winplatform.default_output_name() if shutil.which("setout") else "?"
    out(f"{'' if live else 'state cleared. '}output device → {name}")
    return 0


def cmd_prune(args):
    days, audio_only = "90", False
    dry = envd("DRY", "0")
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--older-than":
            if i + 1 >= len(args):
                die("callrec: --older-than needs a value")
            days = re.sub(r"[^0-9]", "", args[i + 1])
            i += 2
        elif a.startswith("--older-than="):
            days = re.sub(r"[^0-9]", "", a.split("=", 1)[1])
            i += 1
        elif a == "--audio-only":
            audio_only = True
            i += 1
        elif a == "--dry-run":
            dry = "1"
            i += 1
        else:
            die(f"unknown prune flag: {a}")
    try:
        ndays = int(days)
    except ValueError:
        die(f"ValueError: invalid literal for int() with base 10: {days!r}")
    is_dry = dry == "1"
    # ponytail: mirrors bin/callrec exactly, including that a prune without --audio-only
    # deletes whole folders (its comment says audio only; reported, not changed here).
    root = DIR
    cutoff = time.time() - ndays * 86400
    freed = 0
    for name in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        d = os.path.join(root, name)
        mp = os.path.join(d, "meta.json")
        if not os.path.isdir(d) or not os.path.exists(mp):
            continue
        try:
            with open(mp, encoding="utf-8") as f:
                started = json.load(f).get("started_epoch") or os.path.getmtime(mp)
        except (json.JSONDecodeError, OSError):
            started = os.path.getmtime(mp)
        if started >= cutoff:
            continue
        if audio_only:
            for f in os.listdir(d):
                if f.endswith((".m4a", ".wav")):
                    p = os.path.join(d, f)
                    freed += os.path.getsize(p)
                    out(f"{'would drop' if is_dry else 'dropped'} audio {name}/{f}")
                    if not is_dry:
                        os.remove(p)
        else:
            freed += sum(os.path.getsize(os.path.join(d, f)) for f in os.listdir(d))
            out(f"{'would delete' if is_dry else 'deleted'} {name}")
            if not is_dry:
                shutil.rmtree(d)
    out(f"{freed / 1e6:.1f} MB {'reclaimable' if is_dry else 'reclaimed'}")
    if not is_dry:
        index(quiet=True)
    return 0


USAGE = """usage:
  callrec start [-r] [label]   record a call (-r = in-person, mic only)
  callrec stop                 stop, transcribe, merge, index
  callrec transcribe <dir>     re-transcribe an existing call folder
  callrec analyze <dir>        classify, then points, action items, sentiment (Claude)
  callrec pdf <dir>            render analysis.md as analysis.pdf (offline)
  callrec settings [key value] summary-language / interface-language / call-language
  callrec status               recording? is the output device stuck?
  callrec fix-audio            recover after a crash (restores output device)
  callrec index                rebuild ~/Calls/INDEX.md
  callrec prune [--older-than 90d] [--audio-only] [--dry-run]
"""
if IS_NT:
    USAGE = USAGE.replace("recover after a crash (restores output device)",
                          "recover after a crash (clears stale state, checks devices)")


def usage():
    if sys.stderr is not None:
        sys.stderr.write(USAGE)
        sys.stderr.flush()
    return 1


COMMANDS = {
    "start": cmd_start, "stop": cmd_stop, "transcribe": cmd_transcribe, "gist": cmd_gist,
    "analyze": cmd_analyze, "analyse": cmd_analyze, "pdf": cmd_pdf,
    "settings": cmd_settings, "index": cmd_index, "status": cmd_status,
    "fix-audio": cmd_fix_audio, "prune": cmd_prune,
}


def setup_streams():
    # UTF-8 out whatever the console code page, and line-buffered so our lines and a child's
    # (merge-tracks, settings) reach a log file in the order they were printed.
    for s in (sys.stdout, sys.stderr):
        if s is None:
            continue
        try:
            s.reconfigure(encoding="utf-8", errors="replace", line_buffering=True,
                          newline="\n")
        except (AttributeError, ValueError, OSError):
            pass


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    setup_streams()
    fix_path()
    cmd = argv[0] if argv else ""
    fn = COMMANDS.get(cmd)
    if fn is None:
        return usage()
    try:
        return fn(argv[1:]) or 0
    except Die as e:
        return e.code


if __name__ == "__main__":
    sys.exit(main())
