"""Everything in the Windows port that differs between Windows and POSIX, behind one seam.

The CLI (callrec_win.py) and the recorder (recorder.py) are platform-neutral and call only
this module for processes, notifications, devices and tool lookup, which is what lets the
whole CLI run on a Mac for the tests.

ponytail: on Windows `os.kill(pid, 0)` is not a liveness probe -- it calls TerminateProcess
and KILLS the process. Liveness here is OpenProcess + GetExitCodeProcess via ctypes, and
nothing in the Windows path may ever call os.kill.
"""

import base64
import html
import json
import os
import posixpath
import shutil
import signal
import subprocess
import sys
import threading

IS_NT = os.name == "nt"

# Win32 process creation flags (winbase.h). Spelled out so this module imports on POSIX.
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
DETACHED_PROCESS = 0x00000008      # never used: its children open console windows

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SYNCHRONIZE = 0x00100000
STILL_ACTIVE = 259
ERROR_ACCESS_DENIED = 5
WAIT_TIMEOUT = 0x102

# PowerShell's own AppUserModelID: a toast needs a registered AUMID, and this one is
# registered on every Windows 10/11 install, so no installer step is needed for toasts.
POWERSHELL_AUMID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"


# --------------------------------------------------------------------------- processes

def no_window_kwargs(is_nt=None):
    """subprocess kwargs for EVERY child on Windows: no console window flashes up.

    ponytail: the tray runs under pythonw, which has no console; without CREATE_NO_WINDOW
    each ffmpeg / whisper / python child would open its own black window for its lifetime.
    """
    if IS_NT if is_nt is None else is_nt:
        return {"creationflags": CREATE_NO_WINDOW}
    return {}


STD_STREAMS = (("stdin", 0), ("stdout", 1), ("stderr", 2))


def inherit_std_kwargs(kw, is_nt=None):
    """On Windows, name our own stdin/stdout/stderr explicitly when the caller left all three
    to inheritance.

    ponytail: CREATE_NO_WINDOW gives the child a console of its own. Without
    STARTF_USESTDHANDLES (which subprocess sets only when at least one stream is given), the
    child's std handles are that hidden console's -- everything a shared module printed
    ("classified as WORK", "2 turns, ...", settings output) vanished instead of reaching our
    pipe or terminal (CI run 49010865330). Under pythonw there are no valid fds; then nothing
    is changed and the output goes nowhere, as before.
    """
    if not (IS_NT if is_nt is None else is_nt):
        return kw
    if any(kw.get(name) is not None for name, _ in STD_STREAMS) or \
            kw.get("input") is not None or kw.get("capture_output"):
        return kw
    for name, fd in STD_STREAMS:
        try:
            os.fstat(fd)
        except OSError:
            continue
        kw[name] = fd
    return kw


def run(argv, **kw):
    """subprocess.run with the no-window flag on Windows."""
    kw.update(no_window_kwargs())
    return subprocess.run(argv, **inherit_std_kwargs(kw))


def popen(argv, **kw):
    """subprocess.Popen with the no-window flag on Windows."""
    kw.update(no_window_kwargs())
    return subprocess.Popen(argv, **inherit_std_kwargs(kw))


def detached_flag_sets(is_nt=None):
    """The creationflags to try, in order, for a detached child on Windows.

    Breakaway first, so a recorder started from a terminal or a job-wrapped launcher survives
    that job closing. A job without JOB_OBJECT_LIMIT_BREAKAWAY_OK refuses it with access
    denied, hence the fallback. Never DETACHED_PROCESS (see no_window_kwargs).
    """
    if not (IS_NT if is_nt is None else is_nt):
        return []
    base = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    return [base | CREATE_BREAKAWAY_FROM_JOB, base]


def spawn_detached(argv, log_path, env=None, cwd=None):
    """Start argv in the background, outliving us. Output goes to log_path (truncated).

    ponytail: output to a FILE, never a pipe. A detached child that inherits a pipe keeps it
    open for its whole life, and whoever reads that pipe (the tray, a test) hangs until the
    recording ends.
    """
    with open(log_path, "wb") as log:
        kw = dict(stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                  env=env, cwd=cwd, close_fds=True)
        if not IS_NT:
            return subprocess.Popen(argv, start_new_session=True, **kw)
        flag_sets = detached_flag_sets()
        for i, flags in enumerate(flag_sets):
            try:
                return subprocess.Popen(argv, creationflags=flags, **kw)
            except OSError:
                if i == len(flag_sets) - 1:
                    raise


def _kernel32():
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    k.GetExitCodeProcess.restype = wintypes.BOOL
    k.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    k.WaitForSingleObject.restype = wintypes.DWORD
    k.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    k.GetProcessTimes.restype = wintypes.BOOL
    k.CloseHandle.argtypes = (wintypes.HANDLE,)
    return k


def _nt_pid_alive(pid):
    import ctypes
    from ctypes import wintypes
    k = _kernel32()
    h = k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, pid)
    if not h:
        # exists but belongs to someone we may not query (another user, a protected process)
        return ctypes.get_last_error() == ERROR_ACCESS_DENIED
    try:
        code = wintypes.DWORD()
        if not k.GetExitCodeProcess(h, ctypes.byref(code)):
            return False
        if code.value != STILL_ACTIVE:
            return False
        # a process that really exited with code 259 also reads STILL_ACTIVE; the wait settles it
        return k.WaitForSingleObject(h, 0) == WAIT_TIMEOUT
    finally:
        k.CloseHandle(h)


def pid_alive(pid):
    """True while process `pid` exists. Never os.kill on Windows (see module docstring)."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if IS_NT:
        return _nt_pid_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _nt_creation_time(pid):
    import ctypes
    from ctypes import wintypes
    k = _kernel32()
    h = k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return None
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not k.GetProcessTimes(h, *[ctypes.byref(t) for t in times]):
            return None
        c = times[0]
        return str((c.dwHighDateTime << 32) | c.dwLowDateTime)
    finally:
        k.CloseHandle(h)


def process_identity(pid):
    """pid + creation time, as a string: tells our recorder from a later process that was
    handed the same pid. None when the process is gone or cannot be inspected."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0 or not pid_alive(pid):
        return None
    if IS_NT:
        return _nt_creation_time(pid)
    try:
        p = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True,
                           text=True, env=dict(os.environ, LC_ALL="C"), timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = " ".join(p.stdout.split())
    return out if p.returncode == 0 and out else None


def write_identity(path, pid, **extra):
    data = dict(extra, pid=int(pid), created=process_identity(pid))
    atomic_write(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    return data


def read_identity(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def identity_matches(path, pid):
    """Is `pid` still the very process recorded in the identity file at `path`?

    ponytail: PID reuse is real on Windows (pids are recycled quickly). Without this, a stale
    callrec.pid could make `stop` or `fix-audio` kill an unrelated program, or make `start`
    refuse with "already recording". No identity file means: not ours.
    """
    data = read_identity(path)
    try:
        if not data or int(data.get("pid")) != int(pid):
            return False
    except (TypeError, ValueError):
        return False
    if not pid_alive(pid):
        return False
    created = data.get("created")
    if created is None:
        # identity could not be read when the recorder started (no `ps`): liveness is all we have
        return True
    return process_identity(pid) == created


def kill_tree(pid):
    """Kill pid and everything it started (the recorder and its ffmpeg encoders)."""
    pid = int(pid)
    if IS_NT:
        run(["taskkill", "/PID", str(pid), "/T", "/F"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    try:
        if os.getpgid(pid) == pid:      # spawned with start_new_session: a group of its own
            os.killpg(pid, signal.SIGKILL)
            return
    except OSError:
        pass
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


def terminate(proc):
    """Ask a child to stop (POSIX SIGTERM), or kill its tree on Windows."""
    if proc.poll() is not None:
        return
    if IS_NT:
        kill_tree(proc.pid)
    else:
        try:
            proc.terminate()
        except OSError:
            pass


# --------------------------------------------------------------------------- files

def atomic_write(path, text):
    """Write text (UTF-8, LF) via a temp file and os.replace.

    ponytail: on Windows os.replace fails with PermissionError while another process has the
    target open (an editor, the indexer, antivirus). A short retry rides that out.
    """
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    replace_retry(tmp, path)


def replace_retry(src, dst, tries=20, delay=0.05):
    import time
    for i in range(tries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if not IS_NT or i == tries - 1:
                raise
            time.sleep(delay)


# --------------------------------------------------------------------------- tools

def tool_dirs(home, localappdata):
    """Directories the Windows CLI puts in front of PATH, so a tray-started run (which gets a
    bare environment) still finds claude, ffmpeg and whisper-cli (a69efb8 on the Mac)."""
    dirs = [os.path.join(home, ".local", "bin"), os.path.join(home, "bin")]
    if localappdata:
        base = os.path.join(localappdata, "FreeCallRecorder")
        dirs += [os.path.join(base, "ffmpeg"), os.path.join(base, "ffmpeg", "bin"),
                 os.path.join(base, "whisper")]
    return dirs


def augmented_path(path, home, localappdata=None, is_nt=None):
    """PATH as the CLI should see it.

    Windows: our tool dirs PREPENDED (the pinned whisper-cli with --vad wins over any other).
    POSIX: ~/.local/bin APPENDED when missing -- exactly what bin/callrec does.
    """
    is_nt = IS_NT if is_nt is None else is_nt
    sep = ";" if is_nt else ":"
    parts = [p for p in (path or "").split(sep) if p]
    if is_nt:
        norm = {os.path.normcase(p) for p in parts}
        front = [d for d in tool_dirs(home, localappdata) if os.path.normcase(d) not in norm]
        return sep.join(front + parts)
    # ponytail: posixpath, not os.path -- is_nt=False must give a POSIX PATH on any host
    local = posixpath.join(home, ".local", "bin")
    if local not in parts:
        parts.append(local)
    return sep.join(parts)


def parse_cmd(value):
    """An override env var: a JSON list (argv) or a plain path. None when unusable."""
    if not value:
        return None
    v = value.strip()
    if v.startswith("["):
        try:
            cmd = json.loads(v)
        except ValueError:
            return None
        if isinstance(cmd, list) and cmd and all(isinstance(c, str) and c for c in cmd):
            return cmd
        return None
    return [v]


def find_tool(name, override_var=None, env=None, which=shutil.which):
    """argv for a tool: the override env var if set, else `name` on PATH. None if absent."""
    env = os.environ if env is None else env
    if override_var and env.get(override_var):
        return parse_cmd(env.get(override_var))
    found = which(name, path=env.get("PATH"))
    return [found] if found else None


def _npm_shim_target(shim):
    """The program an npm `.cmd` shim really runs: `"%dp0%\\node_modules\\...\\cli.js"`."""
    import re
    try:
        with open(shim, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return None
    # the shim also names "%dp0%\node.exe" (the node to use, if bundled) -- not the target
    found = [m for m in re.findall(r'"%dp0%\\([^"%]+\.(?:js|exe))"', text, re.I)
             if m.lower() != "node.exe"]
    if not found:
        return None
    return os.path.join(os.path.dirname(shim), *found[-1].split("\\"))


def find_claude(env=None, is_nt=None, which=shutil.which, exists=os.path.isfile):
    """argv that runs Claude Code, or None.

    Order: $CALLREC_CLAUDE_CMD; POSIX: `claude` on PATH (bin/callrec's `command -v claude`);
    Windows: claude.exe on PATH, %USERPROFILE%\\.local\\bin\\claude.exe (native installer),
    then the npm install -- its `.cmd` shim is parsed for the real target and run directly
    (node + cli.js), because a `.cmd` goes through cmd.exe, which cannot carry a multi-line
    prompt argument intact.
    """
    import ntpath
    env = os.environ if env is None else env
    is_nt = IS_NT if is_nt is None else is_nt
    P = ntpath if is_nt else os.path      # Windows paths even when simulated elsewhere
    if env.get("CALLREC_CLAUDE_CMD"):
        cmd = parse_cmd(env["CALLREC_CLAUDE_CMD"])
        if cmd:
            return cmd
    path = env.get("PATH")
    if not is_nt:
        found = which("claude", path=path)
        return [found] if found else None
    found = which("claude.exe", path=path)
    if found:
        return [found]
    home = env.get("USERPROFILE") or os.path.expanduser("~")
    native = P.join(home, ".local", "bin", "claude.exe")
    if exists(native):
        return [native]
    shims = []
    shim = which("claude.cmd", path=path)
    if shim:
        shims.append(shim)
    if env.get("APPDATA"):
        shims.append(P.join(env["APPDATA"], "npm", "claude.cmd"))
    for shim in shims:
        if not exists(shim):
            continue
        target = _npm_shim_target(shim)
        if not target:
            target = P.join(P.dirname(shim), "node_modules", "@anthropic-ai", "claude-code",
                            "cli.js")
        if not exists(target):
            continue
        if target.lower().endswith(".exe"):
            return [target]
        node = P.join(P.dirname(shim), "node.exe")
        if not exists(node):
            node = which("node.exe", path=path) or which("node", path=path)
        if node:
            return [node, target]
    return None


# --------------------------------------------------------------------------- notifications

def xml_text(s):
    """Text for a toast XML element: <, >, &, and both quotes escaped (no raw ' remains,
    which matters because the XML sits inside a PowerShell single-quoted string)."""
    return html.escape(str(s), quote=True)


def toast_script(title, subtitle, body, aumid=POWERSHELL_AUMID):
    xml = ('<toast><visual><binding template="ToastGeneric">'
           f"<text>{xml_text(title)}</text><text>{xml_text(subtitle)}</text>"
           f"<text>{xml_text(body)}</text></binding></visual></toast>")
    aumid_ps = aumid.replace("'", "''")
    return (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, "
        "ContentType = WindowsRuntime] | Out-Null\n"
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, "
        "ContentType = WindowsRuntime] | Out-Null\n"
        "$x = New-Object Windows.Data.Xml.Dom.XmlDocument\n"
        f"$x.LoadXml('{xml}')\n"
        "$t = [Windows.UI.Notifications.ToastNotification]::new($x)\n"
        f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{aumid_ps}')"
        ".Show($t)\n")


def powershell_exe(env=None):
    """Windows PowerShell 5.1: the one that can load WinRT types (pwsh 7 cannot)."""
    env = os.environ if env is None else env
    root = env.get("SystemRoot") or env.get("SYSTEMROOT") or r"C:\Windows"
    p = os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    return p if os.path.isfile(p) else "powershell.exe"


def toast_argv(title, subtitle, body, env=None):
    # -EncodedCommand (UTF-16LE base64): no quoting layer between us and PowerShell, so a
    # Hebrew title or a quote in a call label cannot break the command line.
    enc = base64.b64encode(toast_script(title, subtitle, body).encode("utf-16-le")).decode()
    return [powershell_exe(env), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-WindowStyle", "Hidden", "-EncodedCommand", enc]


def osascript_argv(title, subtitle, body):
    # byte-for-byte the AppleScript bin/callrec builds, line continuation spaces included
    return ["osascript", "-e", f'display notification "{body}"       with title "{title}" '
                               f'subtitle "{subtitle}"']


def notify(title, subtitle, body, env=None):
    """Show a desktop notification. Never raises: a missed toast must not fail a transcript.

    $CALLREC_NOTIFY_CMD (JSON argv) replaces the platform notifier and is called with
    title, subtitle and body appended -- the tests' seam, usable for any other notifier.
    """
    env = os.environ if env is None else env
    custom = parse_cmd(env.get("CALLREC_NOTIFY_CMD"))
    if custom:
        argv = custom + [title, subtitle, body]
    elif IS_NT:
        argv = toast_argv(title, subtitle, body, env)
    else:
        argv = osascript_argv(title, subtitle, body)
    try:
        run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=30, env=dict(env))
        return True
    except (OSError, subprocess.SubprocessError):
        return False


# --------------------------------------------------------------------------- devices

def device_friendly_name(dev, create_device):
    """FriendlyName of what pycaw's GetSpeakers/GetMicrophone returned, or "?".

    ponytail: newer pycaw returns an already-wrapped AudioDevice from GetSpeakers (it has
    FriendlyName, and CreateDevice on it raises AttributeError); older pycaw and
    GetMicrophone return the raw IMMDevice, which must go through CreateDevice. Accept both.
    """
    if dev is None:
        return "?"
    name = getattr(dev, "FriendlyName", None)
    if name is None:
        name = create_device(dev).FriendlyName
    return name or "?"


def _pycaw_name(getter):
    """Ask pycaw in a short-lived thread that owns its COM apartment.

    ponytail: PortAudio CoInitializes the recorder's main thread its own way, and a tray
    worker thread was never initialised at all; comtypes then fails with RPC_E_CHANGED_MODE
    or CO_E_NOTINITIALIZED, the broad except turns that into "?", and default-device change
    detection dies silently. A fresh thread with its own CoInitialize avoids both.
    """
    result = ["?"]

    def work():
        try:
            import comtypes
            from pycaw.pycaw import AudioUtilities
        except Exception:      # pycaw/comtypes missing: unknown
            return
        try:
            comtypes.CoInitialize()
        except Exception:
            return
        try:
            result[0] = device_friendly_name(getattr(AudioUtilities, getter)(),
                                             AudioUtilities.CreateDevice)
        except Exception:      # COM failure, no device: unknown
            pass
        finally:
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass

    t = threading.Thread(target=work, name="pycaw", daemon=True)
    t.start()
    t.join(timeout=10)
    return result[0]


def default_output_name():
    """Name of the default playback device, or "?".

    ponytail: pycaw (Core Audio via COM) only -- never PortAudio. `status` runs this, and
    opening PortAudio enumerates and may wake every audio device, which the tray's 5-second
    status poll must not do.
    """
    if IS_NT:
        return _pycaw_name("GetSpeakers")
    setout = shutil.which("setout")
    if not setout:
        return "?"
    try:
        # read-only: setout without arguments prints the current device, switches nothing
        p = subprocess.run([setout], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return "?"
    return p.stdout.strip() or "?"


def default_input_name():
    """Name of the default recording device, or "?" (pycaw; Windows only)."""
    if not IS_NT:
        return "?"
    return _pycaw_name("GetMicrophone")


def open_path(path):
    """Open a file or folder with its default app."""
    if IS_NT:
        os.startfile(path)            # noqa: the Windows-only API is the point
        return
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    subprocess.Popen([opener, path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def short_path(path):
    """The 8.3 short form of a non-ASCII path on Windows, so a narrow-argv program (whisper-cli)
    can open it. ASCII paths, other platforms, and volumes with 8.3 names disabled: unchanged."""
    if os.name != "nt":
        return path
    try:
        path.encode("ascii")
        return path
    except UnicodeEncodeError:
        pass
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(32768)
        n = ctypes.windll.kernel32.GetShortPathNameW(path, buf, len(buf))
        if 0 < n < len(buf):
            return buf.value
    except (OSError, AttributeError):
        pass
    return path
