"""Shared test plumbing for the Windows port: hermetic environments, fake tools, runners.

Every CLI run gets a temp HOME/USERPROFILE, CALLREC_DIR and CALLREC_STATE and an environment
built from scratch, so nothing reaches the real ~/Calls, ~/.local/bin/claude or ollama.

Fake tools are Python scripts. They are reached two ways:
  - CALLREC_WHISPER_CMD / CALLREC_OLLAMA_CMD / CALLREC_CLAUDE_CMD = [python, fake.py]
    (JSON argv) -- works on Windows, where a .py on PATH is not an executable;
  - on POSIX only, also as executables on PATH (tiny sh wrappers), which is the only way
    the bash bin/callrec can find them for the differential tests.
"""

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
WIN = os.path.dirname(HERE)
REPO = os.path.dirname(WIN)
BIN = os.path.join(REPO, "bin")
FAKES = os.path.join(HERE, "fakes")
GOLDEN = os.path.join(HERE, "golden")
CLI = os.path.join(WIN, "callrec_win.py")
BASH_CLI = os.path.join(BIN, "callrec")
IS_NT = os.name == "nt"

if WIN not in sys.path:
    sys.path.insert(0, WIN)

FAKE = {"whisper-cli": "fake_whisper.py", "ollama": "fake_ollama.py",
        "claude": "fake_claude.py"}
OVERRIDE = {"whisper-cli": "CALLREC_WHISPER_CMD", "ollama": "CALLREC_OLLAMA_CMD",
            "claude": "CALLREC_CLAUDE_CMD"}


def fake_python():
    """The interpreter the fake tools run under.

    ponytail: a Windows venv's python.exe is a launcher that runs the real interpreter as ITS
    child, so a fake started through it reported the launcher as its parent instead of the
    callrec that ran it (marker test, CI run 49010865330). The real whisper-cli.exe has no such
    hop; the base interpreter matches that. The fakes are stdlib-only, so no venv is needed."""
    if os.name == "nt" and sys.prefix != sys.base_prefix:
        base = getattr(sys, "_base_executable", "")
        if base and os.path.isfile(base):
            return base
    return sys.executable


def fake_argv(script):
    return [fake_python(), os.path.join(FAKES, script)]


def real_tool(name):
    """A real ffmpeg/ffprobe for the tests: PATH, else where install.ps1 puts it."""
    found = shutil.which(name)
    if found:
        return found
    for base in (os.environ.get("LOCALAPPDATA"),):
        if base:
            for sub in ("ffmpeg", os.path.join("ffmpeg", "bin")):
                p = os.path.join(base, "FreeCallRecorder", sub, name + ".exe")
                if os.path.isfile(p):
                    return p
    if not IS_NT:
        for d in ("/opt/homebrew/bin", "/usr/local/bin"):
            p = os.path.join(d, name)
            if os.path.isfile(p):
                return p
    return None


def bash_available():
    """The bash CLI can run only on a Mac-like POSIX box (it hard-codes /usr/bin/python3)."""
    return (not IS_NT and shutil.which("bash") is not None
            and os.path.exists("/usr/bin/python3"))


def mkexe(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def tool_bin(root, tools=(), links=("ffmpeg", "ffprobe")):
    """POSIX: a bin dir with sh wrappers for the named fakes and symlinks to real tools.
    Used instead of /opt/homebrew/bin on PATH, so a real whisper-cli or ollama can never
    be picked up by accident."""
    d = os.path.join(root, "bin")
    os.makedirs(d, exist_ok=True)
    if IS_NT:
        return d
    for t in tools:
        mkexe(os.path.join(d, t),
              f'#!/bin/sh\nexec "{sys.executable}" "{os.path.join(FAKES, FAKE[t])}" "$@"\n')
    for name in links:
        real = real_tool(name)
        if real and not os.path.exists(os.path.join(d, name)):
            os.symlink(real, os.path.join(d, name))
    return d


def base_env(root, tools=(), on_path=None, extra=None):
    """A from-scratch environment rooted at `root`.

    tools: which fakes exist ("whisper-cli", "ollama", "claude").
    on_path: POSIX only -- reach the fakes through PATH wrappers (for bash) instead of the
    CALLREC_*_CMD overrides. Default: overrides on Windows, PATH on POSIX.
    """
    home = os.path.join(root, "home")
    os.makedirs(home, exist_ok=True)
    on_path = (not IS_NT) if on_path is None else (on_path and not IS_NT)
    env = {
        "HOME": home,
        "CALLREC_DIR": os.path.join(root, "Calls"),
        "CALLREC_STATE": os.path.join(root, "state"),
        "CALLREC_NO_ANALYZE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    os.makedirs(env["CALLREC_STATE"], exist_ok=True)
    bindir = tool_bin(root, tools if on_path else ())
    if IS_NT:
        sysroot = os.environ.get("SYSTEMROOT", r"C:\Windows")
        local = os.path.join(home, "AppData", "Local")
        env.update({
            "USERPROFILE": home, "LOCALAPPDATA": local,
            "APPDATA": os.path.join(home, "AppData", "Roaming"),
            "SYSTEMROOT": sysroot, "SystemRoot": sysroot,
            "TEMP": os.environ.get("TEMP", root), "TMP": os.environ.get("TMP", root),
            "COMSPEC": os.environ.get("COMSPEC", os.path.join(sysroot, "System32", "cmd.exe")),
            "PATHEXT": os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD"),
            "PATH": os.pathsep.join([bindir, os.path.join(sysroot, "System32"), sysroot]),
        })
        os.makedirs(local, exist_ok=True)
        ff = real_tool("ffmpeg")
        if ff:
            env["CALLREC_FFMPEG"] = ff
    else:
        env.update({"PATH": os.pathsep.join([bindir, "/usr/bin", "/bin"]),
                    "LC_ALL": "en_US.UTF-8", "LANG": "en_US.UTF-8",
                    "TMPDIR": os.environ.get("TMPDIR", "/tmp")})
    if not on_path:
        for t in tools:
            env[OVERRIDE[t]] = json.dumps(fake_argv(FAKE[t]))
    if extra:
        env.update(extra)
    return env


def decode(b):
    return b.decode("utf-8", "replace") if isinstance(b, bytes) else (b or "")


def run_cli(args, env, timeout=120, cwd=None, use_bash=False, stdout_file=None):
    """Run the Windows CLI (or bash bin/callrec). Returns (rc, stdout, stderr) as text."""
    argv = (["bash", BASH_CLI] if use_bash else [sys.executable, CLI]) + list(args)
    if stdout_file:
        # ponytail: `start` leaves a recorder running; never read its output through a pipe
        with open(stdout_file, "wb") as f:
            p = subprocess.run(argv, env=env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=f,
                               stderr=subprocess.STDOUT, timeout=timeout)
        with open(stdout_file, "rb") as f:
            return p.returncode, decode(f.read()), ""
    p = subprocess.run(argv, env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                       capture_output=True, timeout=timeout)
    return p.returncode, decode(p.stdout), decode(p.stderr)


def write_meta(d, **meta):
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "meta.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(meta, f, indent=2, ensure_ascii=False)
        f.write("\n")


def make_call(calls, name, mode="call", epoch=1786694400, started_at="2026-08-14T10:00:00+01:00",
              duration=1800, **more):
    """A call folder with meta.json shaped like bin/callrec's (cf. tests/e2e.sh make_call)."""
    d = os.path.join(calls, name)
    tracks = {"room": "room.m4a"} if mode == "room" else {"me": "me.m4a", "them": "them.m4a"}
    meta = {"label": name, "mode": mode, "tracks": tracks, "started_at": started_at,
            "started_epoch": epoch, "duration_seconds": duration, "callrec_version": 2,
            "gist": ""}
    meta.update(more)
    write_meta(d, **meta)
    return d


def ffmpeg_lavfi(out, spec, rate, channels, seconds=None, af=None):
    """Synthesise audio with ffmpeg's lavfi (sine / anullsrc) into a wav or m4a."""
    ff = real_tool("ffmpeg")
    argv = [ff, "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i", spec]
    if af:
        argv += ["-af", af]
    if seconds is not None:
        argv += ["-t", str(seconds)]
    argv += ["-ar", str(rate), "-ac", str(channels)]
    if out.endswith(".m4a"):
        argv += ["-c:a", "aac", "-b:a", "64k"]
    else:
        argv += ["-c:a", "pcm_s16le"]
    subprocess.run(argv + [out], check=True)
    return out


def empty_wav(path, rate=48000, channels=1):
    with wave.open(path, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
    return path


def decode_pcm(path, rate=8000):
    """Decode any audio file to mono s16 samples (array) with the real ffmpeg."""
    import array
    p = subprocess.run([real_tool("ffmpeg"), "-nostdin", "-loglevel", "error", "-i", path,
                        "-f", "s16le", "-ac", "1", "-ar", str(rate), "-"],
                       capture_output=True, check=True)
    a = array.array("h")
    a.frombytes(p.stdout[:len(p.stdout) // 2 * 2])
    if sys.byteorder == "big":
        a.byteswap()
    return a


def onset(path, threshold=1000, rate=8000):
    """Seconds from the start of `path` to the first sample louder than threshold."""
    a = decode_pcm(path, rate)
    for i, x in enumerate(a):
        if abs(x) > threshold:
            return i / rate
    return None


def probe_duration(path):
    """Container duration in seconds via ffprobe; None if ffprobe cannot read the file."""
    p = subprocess.run([real_tool("ffprobe"), "-v", "error", "-show_entries",
                        "format=duration", "-of", "csv=p=0", path], capture_output=True)
    try:
        return float(decode(p.stdout).strip()) if p.returncode == 0 else None
    except ValueError:
        return None


def end_recorder(env):
    """Test teardown: kill a recorder still running in env's CALLREC_STATE, then clear its
    state. fix-audio alone no longer does this -- it never touches a live recording."""
    import winplatform
    state = env["CALLREC_STATE"]
    try:
        pid = int(read_text(os.path.join(state, "callrec.pid")).strip())
    except (OSError, ValueError):
        pid = None
    if pid is not None and winplatform.identity_matches(
            os.path.join(state, "callrec.recorder.json"), pid):
        winplatform.kill_tree(pid)
    run_cli(["fix-audio"], env)


class TempRoot:
    """A temp directory removed afterwards, even with a recorder still holding files."""

    def __init__(self, prefix="callrec-win-"):
        self.path = tempfile.mkdtemp(prefix=prefix)

    def cleanup(self):
        shutil.rmtree(self.path, ignore_errors=True)


def read_text(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()
