#!/usr/bin/env python3
"""FreeCallRecorder tray app for Windows -- app/CallRecBar.swift, in the notification area.

Left-click the icon: it asks which project, then records. Left-click again: stop (the CLI
transcribes in the background). Right-click: the menu (speaker volume, latest PDF, calls
folder, fix audio, languages, quit). Every string comes from callrec-strings.json in the
interface language, exactly as on the Mac.

Two halves, so the behaviour is testable on any machine:
  - TrayCore: the state machine and the menu model. Everything it touches from outside is
    injected -- the CLI runner, the clock, the start dialog, alerts, the file opener, the
    volume backend -- so windows/tests/test_tray.py drives it on a Mac without pystray.
  - TrayShell + the Win32 helpers: pystray, Pillow, pycaw, MessageBoxW, the single-instance
    mutex and right-to-left menu flags. Imported lazily, Windows only.

ponytail: the CLI is always `python callrec_win.py ...` run directly, never callrec.cmd
(a .cmd goes through cmd.exe, which flashes a console and mangles arguments), on a worker
thread (never pystray's loop thread: a tray icon that stops pumping messages looks crashed),
with output to a temp FILE, never a pipe (`start` leaves a recorder running; anything it
inherits a pipe from hangs until the recording ends -- the Mac app beachballed on exactly that).

    pythonw windows\\tray.py        (the installer's Startup shortcut does this)
"""

import json
import logging
import math
import os
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import winplatform  # noqa: E402
from winplatform import IS_NT  # noqa: E402

CLI = os.path.join(HERE, "callrec_win.py")
DIALOG = os.path.join(HERE, "tray_dialog.py")
APP_NAME = "FreeCallRecorder"
MUTEX_NAME = "Local\\FreeCallRecorder.Tray"

VOLUME_STEP = 0.0625          # setvol's step on the Mac: 16 presses from silent to full
TOOLTIP_MAX = 127             # NOTIFYICONDATAW.szTip is 128 WCHARs including the NUL
POLL_SECONDS = 5
TICK_SECONDS = 1

IDLE, RECORDING, TRANSCRIBING = "idle", "recording", "transcribing"

# Icon kinds -- the five looks of the Mac status item (record.circle, waveform.circle in
# orange, stop.circle.fill / mic.circle.fill in red, waveform in orange).
ICON_IDLE, ICON_PENDING = "idle", "pending"
ICON_CALL, ICON_ROOM, ICON_TRANSCRIBING = "recording_call", "recording_room", "transcribing"

# Every interface string key the tray and its dialog use (test_tray checks all 27 languages).
TRAY_KEYS = ("tooltip_record", "tooltip_pending", "speaker_volume", "volume_up", "volume_down",
             "open_latest_pdf", "open_calls", "fix_audio", "settings", "summary_language",
             "interface_language", "call_language", "auto", "quit", "recording_failed",
             "audio_reset")
DIALOG_KEYS = ("record_which", "record_hint", "in_person", "start_recording", "cancel")

# Settings submenu key -> the CLI's spelling (`callrec settings <flag> <code>`).
SETTING_FLAGS = {"summary_language": "summary-language",
                 "interface_language": "interface-language",
                 "call_language": "call-language"}

log = logging.getLogger("callrec.tray")


# --------------------------------------------------------------------------- paths

def envd(env, name, default=""):
    """${NAME:-default}, as callrec_win.envd: an empty value counts as unset."""
    v = env.get(name)
    return v if v else default


def calls_dir(env=None):
    env = os.environ if env is None else env
    return envd(env, "CALLREC_DIR", os.path.join(os.path.expanduser("~"), "Calls"))


def state_dir(env=None, is_nt=None):
    """The CLI's state dir (callrec_win.default_state_dir), so the tray reads the same
    callrec.current the CLI writes. CALLREC_STATE wins, as for the CLI."""
    env = os.environ if env is None else env
    is_nt = IS_NT if is_nt is None else is_nt
    if envd(env, "CALLREC_STATE"):
        return env["CALLREC_STATE"]
    if is_nt:
        base = env.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData",
                                                       "Local")
        return os.path.join(base, "FreeCallRecorder", "state")
    return "/tmp"


def last_project_path():
    """%USERPROFILE%\\.callrec-last-project (~/.callrec-last-project on the Mac)."""
    return os.path.join(os.path.expanduser("~"), ".callrec-last-project")


def strings_candidates(env=None):
    """Where callrec-strings.json is looked for: $CALLREC_STRINGS (what the CLI's settings
    module honours too), beside this file (installed), then ../bin (the repo) -- the Mac's
    "app bundle, then ~/bin" order, in Windows terms."""
    env = os.environ if env is None else env
    out = []
    if envd(env, "CALLREC_STRINGS"):
        out.append(env["CALLREC_STRINGS"])
    out.append(os.path.join(HERE, "callrec-strings.json"))
    out.append(os.path.normpath(os.path.join(HERE, "..", "bin", "callrec-strings.json")))
    return out


def load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


# --------------------------------------------------------------------------- strings

class Strings:
    """callrec-strings.json + settings.json, as CallRecBar.swift reads them.

    reload() re-reads both; the tray calls it on every poll and before every menu, so a
    language changed from the CLI shows up without a restart (the Mac re-reads settings at
    each menu open).
    """

    def __init__(self, calls_dir_path, candidates=None):
        self.calls_dir = calls_dir_path
        self.candidates = list(candidates) if candidates else strings_candidates()
        self.data = {}
        self.settings = {}
        self.reload()

    def reload(self):
        """Re-read both files. True when anything visible may have changed."""
        data = {}
        for path in self.candidates:
            loaded = load_json(path)
            if loaded is not None:
                data = loaded
                break
        settings = load_json(os.path.join(self.calls_dir, "settings.json")) or {}
        changed = data != self.data or settings != self.settings
        self.data, self.settings = data, settings
        return changed

    @property
    def order(self):
        o = self.data.get("_order")
        return [c for c in o if isinstance(c, str)] if isinstance(o, list) and o else ["en"]

    @property
    def languages(self):
        langs = self.data.get("_languages")
        return langs if isinstance(langs, dict) else {}

    def setting(self, key):
        """A language setting's code, validated against _order (Swift's setting()):
        anything else -- missing, not a string, an unknown code -- is the fallback,
        "auto" for call_language and "en" for the others."""
        fallback = "auto" if key == "call_language" else "en"
        v = self.settings.get(key)
        return v if isinstance(v, str) and v in self.order else fallback

    def native(self, code):
        entry = self.languages.get(code)
        name = entry.get("native") if isinstance(entry, dict) else None
        return name if isinstance(name, str) and name else code

    def rtl(self):
        """Hebrew and Arabic menus run right to left (_languages[code].rtl)."""
        entry = self.languages.get(self.setting("interface_language"))
        return bool(entry.get("rtl")) if isinstance(entry, dict) else False

    def tr(self, key, **subs):
        """A UI string in the interface language, English when the translation is missing,
        and the key itself when even that is missing -- never an empty menu item."""
        ui = self.data.get("ui")
        table = ui.get(key) if isinstance(ui, dict) else None
        table = table if isinstance(table, dict) else {}
        s = table.get(self.setting("interface_language")) or table.get("en") or key
        for k, v in subs.items():
            s = s.replace("{" + k + "}", str(v))
        return s


# --------------------------------------------------------------------------- pure helpers

def swift_slug(text):
    """CallRecBar.swift's slug(): lowercased, spaces -> '-', then only Unicode alphanumerics
    (CharacterSet.alphanumerics = general categories L*, M*, N*) plus '-' and '_' survive.

    ponytail: NOT the CLI's slug. No '.', no trimming of '-', and marks are kept, so 'İ'
    becomes 'i' + U+0307 (Swift and Python both lowercase it to two scalars). The CLI then
    applies its own ASCII slug to the folder name, exactly as bin/callrec does on the Mac.
    """
    cleaned = text.lower().replace(" ", "-")
    return "".join(c for c in cleaned
                   if c in "-_" or unicodedata.category(c)[0] in ("L", "M", "N"))


def start_args(name, room):
    """`callrec start [-r] <name>` -- the Swift app's argv after the binary."""
    return ["start"] + (["-r"] if room else []) + [name]


def pct_text(level):
    """Swift: Int((v * 100).rounded()) + "%", or "—" when unreadable. rounded() is
    half-away-from-zero; Python's round() is half-to-even, so floor(x + 0.5) instead."""
    if level is None:
        return "—"
    return f"{int(math.floor(level * 100 + 0.5))}%"


def clamp01(v):
    return max(0.0, min(1.0, v))


def fmt_elapsed(secs):
    """String(format: "%d:%02d", secs / 60, secs % 60)"""
    secs = max(0, int(secs))
    return "%d:%02d" % (secs // 60, secs % 60)


def utf16_truncate(text, limit=TOOLTIP_MAX):
    """At most `limit` UTF-16 code units (what szTip counts), never splitting a pair."""
    out, used = [], 0
    for c in text:
        n = 2 if ord(c) > 0xFFFF else 1
        if used + n > limit:
            break
        out.append(c)
        used += n
    return "".join(out)


def count_pending(status_text):
    """Background transcriptions in `callrec status` output: lines "transcribing → ".
    splitlines(), because a Windows text-mode stdout writes CRLF."""
    return sum(1 for line in status_text.splitlines() if line.startswith("transcribing → "))


def latest_pdf(root):
    """analysis.pdf of the newest call that has one; folder names start with
    YYYY-MM-DD_HHMM, so the name order is the time order. None when there is none."""
    try:
        names = sorted(os.listdir(root), reverse=True)
    except OSError:
        return None
    for name in names:
        pdf = os.path.join(root, name, "analysis.pdf")
        if os.path.isfile(pdf):
            return pdf
    return None


class View:
    """What the icon should look like right now."""
    __slots__ = ("kind", "badge", "tooltip")

    def __init__(self, kind, badge, tooltip):
        self.kind, self.badge, self.tooltip = kind, badge, tooltip

    def key(self):
        return (self.kind, self.badge, self.tooltip)

    def __eq__(self, other):
        return isinstance(other, View) and self.key() == other.key()

    def __repr__(self):
        return f"View{self.key()!r}"


class Entry:
    """One menu item, platform-free. The shell turns these into pystray MenuItems."""
    __slots__ = ("text", "action", "enabled", "checked", "default", "visible", "submenu",
                 "separator")

    def __init__(self, text="", action=None, enabled=True, checked=None, default=False,
                 visible=True, submenu=None, separator=False):
        self.text, self.action, self.enabled, self.checked = text, action, enabled, checked
        self.default, self.visible, self.submenu = default, visible, submenu
        self.separator = separator

    def __repr__(self):
        return "Entry(---)" if self.separator else f"Entry({self.text!r})"


SEPARATOR = Entry(separator=True)


class DialogError(Exception):
    """The start dialog did not answer with its JSON (crashed, tkinter missing)."""


# --------------------------------------------------------------------------- the core

class TrayCore:
    """CallRecBar.swift's App class without AppKit. Methods that run the CLI block, so the
    shell calls them on worker threads; tests call them directly."""

    def __init__(self, runner, strings, calls_dir_path, state_dir_path, dialog, alert, opener,
                 volume, last_project=None, clock=time.time, on_render=None, on_menu=None,
                 on_quit=None):
        self.runner = runner          # runner(args) -> combined stdout+stderr text
        self.strings = strings
        self.calls_dir = calls_dir_path
        self.state_dir = state_dir_path
        self.dialog = dialog          # dialog() -> {"ok", "label", "room"}; may raise DialogError
        self.alert = alert            # alert(title, text, warning=bool, rtl=bool)
        self.opener = opener          # opener(path)
        self.volume = volume          # .get() -> 0..1 or None ; .set(level) -> bool
        self.last_project = last_project or last_project_path()
        self.clock = clock
        self.on_render = on_render or (lambda view: None)
        self.on_menu = on_menu or (lambda: None)
        self.on_quit = on_quit or (lambda: None)
        self.state = IDLE
        self.started = clock()
        self.is_room = False
        self.pending = 0              # background transcriptions still running
        # ponytail: the Mac's modal alert and start dialog block its main thread, so a second
        # click cannot start a second flow. Here the flow runs on a worker; this lock is that
        # modality -- a click while a dialog is open or start/stop is in flight is ignored.
        self._busy = threading.Lock()

    # ---------------------------------------------------------------- state from disk
    def launch(self):
        self.adopt_real_state()
        self.refresh_pending()        # a transcription may have outlived a previous run
        self.render()

    def adopt_real_state(self):
        """Ask `callrec status` what is actually happening instead of trusting memory --
        a recording started from the terminal, or before this app was (re)launched, is
        adopted with its true elapsed time (Swift adoptRealState)."""
        status = self.runner(["status"])
        if "recording →" in status:
            if self.state != RECORDING:
                self.state = RECORDING
                self.is_room = self.current_mode() == "room"
                self.started = self.clock() - self.elapsed_from_meta()
            return True
        if self.state == RECORDING:
            self.state = IDLE
        return False

    def current_dir(self):
        try:
            with open(os.path.join(self.state_dir, "callrec.current"), encoding="utf-8",
                      errors="replace") as f:
                p = f.read().strip()
        except OSError:
            return None
        return p or None

    def _meta(self):
        d = self.current_dir()
        return load_json(os.path.join(d, "meta.json")) if d else None

    def current_mode(self):
        meta = self._meta()
        mode = meta.get("mode", "call") if meta else "call"
        return mode if isinstance(mode, str) else "call"

    def elapsed_from_meta(self):
        meta = self._meta()
        try:
            return int(self.clock()) - int(meta["started_epoch"])
        except (TypeError, KeyError, ValueError):
            return 0

    # ---------------------------------------------------------------- view
    def view(self):
        tr = self.strings.tr
        if self.state == RECORDING:
            # different glyph for room mode: a glance says whether the far side is captured
            kind = ICON_ROOM if self.is_room else ICON_CALL
            # the Mac shows the timer as text beside the icon; a tray icon has no text, so
            # the timer lives in the tooltip
            return View(kind, None, fmt_elapsed(self.clock() - self.started))
        if self.state == TRANSCRIBING:
            return View(ICON_TRANSCRIBING, None, "…")
        if self.pending > 0:
            # idle with work pending is still fully clickable; the badge only counts when
            # there is more than one (the Mac's " 2" title)
            return View(ICON_PENDING, self.pending if self.pending > 1 else None,
                        utf16_truncate(tr("tooltip_pending", n=self.pending)))
        return View(ICON_IDLE, None, utf16_truncate(tr("tooltip_record")))

    def render(self):
        self.on_render(self.view())

    def menu_changed(self):
        self.on_menu()

    # ---------------------------------------------------------------- click / start / stop
    def click(self):
        """Left click: toggle. Ignored while transcribing (whisper is busy; clicking again
        helps no one) and while a start/stop flow is already running. True if it acted."""
        if self.state == TRANSCRIBING:
            return False
        if not self._busy.acquire(blocking=False):
            return False
        try:
            # re-read the truth on every click, so the button can never be a no-op because
            # our idea of the world drifted
            self.adopt_real_state()
            self.render()
            if self.state == RECORDING:
                self.stop()
            elif self.state == IDLE:
                self.start()
            return True
        finally:
            self._busy.release()

    def start(self):
        try:
            res = self.dialog()
        except DialogError as e:
            self.failed(str(e))
            return
        if not isinstance(res, dict) or not res.get("ok"):
            return
        name = swift_slug(str(res.get("label") or ""))
        if not name:
            return
        try:
            winplatform.atomic_write(self.last_project, name)
        except OSError as e:
            log.warning("could not save the last project: %s", e)
        room = bool(res.get("room"))
        # `callrec start` probes the devices, which takes a moment: show the recording state
        # optimistically, then correct it from the real result
        self.is_room = room
        self.state = RECORDING
        self.started = self.clock()
        self.render()
        out = self.runner(start_args(name, room))
        if "recording (" not in out:
            # refused (no loopback, already recording): no red dot over a recording that
            # never started
            self.state = IDLE
            self.render()
            self.failed(out)
            return
        self.adopt_real_state()
        self.render()

    def stop(self):
        self.state = TRANSCRIBING     # momentary: `callrec stop` returns once files are final
        self.render()
        out = self.runner(["stop"])
        self.state = IDLE
        # transcription is detached; the CLI posts a toast when it is done, so no modal here
        self.refresh_pending()
        self.render()
        if "no audio recorded" in out:
            self.failed(out)

    def failed(self, message):
        self.alert(self.strings.tr("recording_failed"), message.strip(), warning=True,
                   rtl=self.strings.rtl())

    # ---------------------------------------------------------------- polling
    def refresh_pending(self):
        self.pending = count_pending(self.runner(["status"]))
        return self.pending

    def tick(self):
        """Every second: the recording timer in the tooltip."""
        if self.state == RECORDING:
            self.render()

    def poll(self):
        """Every 5 s: strings/settings re-read, pending count, icon, menu rebuilt.

        ponytail: unconditional, not only while pending > 0 -- one missed reading (a job that
        has not stamped its marker yet) would otherwise leave the badge stuck at zero."""
        self.strings.reload()
        self.refresh_pending()
        self.render()
        self.menu_changed()

    # ---------------------------------------------------------------- menu actions
    def volume_level(self):
        try:
            v = self.volume.get()
        except Exception as e:             # noqa: a COM failure must not kill the menu
            log.warning("volume unreadable: %r", e)
            return None
        if isinstance(v, (int, float)) and not isinstance(v, bool) and 0.0 <= v <= 1.0:
            return float(v)
        return None

    def volume_step(self, delta):
        """setvol "<speakers>" ±0.0625: relative to the current level (0.5 when unreadable,
        as setvol does), clamped to 0..1."""
        base = self.volume_level()
        target = clamp01((0.5 if base is None else base) + delta)
        try:
            self.volume.set(target)
        except Exception as e:             # noqa
            log.warning("volume not set: %r", e)
        self.menu_changed()
        return target

    def volume_up(self):
        return self.volume_step(VOLUME_STEP)

    def volume_down(self):
        return self.volume_step(-VOLUME_STEP)

    def open_calls(self):
        self.opener(self.calls_dir)

    def open_latest_pdf(self):
        """With no PDF yet, the folder rather than nothing."""
        pdf = latest_pdf(self.calls_dir)
        if pdf:
            self.opener(pdf)
        else:
            self.open_calls()

    def fix_audio(self):
        """The one-click version of "something is stuck after a crash"."""
        out = self.runner(["fix-audio"])
        self.alert(self.strings.tr("audio_reset"), out.strip(), warning=False,
                   rtl=self.strings.rtl())

    def valid_setting(self, key, code):
        if key not in SETTING_FLAGS:
            return False
        if key == "call_language" and code == "auto":
            return True
        return isinstance(code, str) and code in self.strings.order

    def pick_setting(self, key, code):
        """Written through the CLI, so validation and the file format live in one place.
        A code that is not in _order (or "auto" for the call language) is refused here."""
        if not self.valid_setting(key, code):
            log.warning("refused setting %s=%r", key, code)
            return False
        self.runner(["settings", SETTING_FLAGS[key], code])
        self.strings.reload()
        # an interface-language change re-renders at once: tooltip and menu in the new language
        self.render()
        self.menu_changed()
        return True

    def quit(self):
        self.on_quit()

    # ---------------------------------------------------------------- menu model
    def language_menu(self, key, title_key, with_auto=False):
        current = self.strings.setting(key)
        items = []
        if with_auto:
            items.append(Entry(self.strings.tr("auto"),
                               action=lambda: self.pick_setting(key, "auto"),
                               checked=current == "auto"))
            items.append(SEPARATOR)
        for code in self.strings.order:
            items.append(Entry(self.strings.native(code),
                               action=lambda c=code: self.pick_setting(key, c),
                               checked=code == current))
        return Entry(self.strings.tr(title_key), submenu=items)

    def menu_model(self):
        """The right-click menu, in CallRecBar.swift's order. Built afresh each time, so the
        volume, the ticks and the language are current."""
        tr = self.strings.tr
        return [
            # left click = the default item; hidden, as the Mac menu has no toggle entry
            Entry(APP_NAME, action=self.click, default=True, visible=False),
            Entry(tr("speaker_volume", pct=pct_text(self.volume_level())), enabled=False),
            Entry(tr("volume_up"), action=self.volume_up),
            Entry(tr("volume_down"), action=self.volume_down),
            SEPARATOR,
            Entry(tr("open_latest_pdf"), action=self.open_latest_pdf),
            Entry(tr("open_calls"), action=self.open_calls),
            Entry(tr("fix_audio"), action=self.fix_audio),
            SEPARATOR,
            Entry(tr("settings"), submenu=[
                self.language_menu("summary_language", "summary_language"),
                self.language_menu("interface_language", "interface_language"),
                SEPARATOR,
                self.language_menu("call_language", "call_language", with_auto=True),
            ]),
            SEPARATOR,
            Entry(tr("quit"), action=self.quit),
        ]


# --------------------------------------------------------------------------- CLI runner

def console_python(exe=None):
    """python.exe beside pythonw.exe when we run windowless: a pythonw child may have no
    usable stdout, and CREATE_NO_WINDOW keeps python.exe from opening a console anyway."""
    exe = exe or sys.executable
    if os.path.basename(exe).lower() == "pythonw.exe":
        sibling = os.path.join(os.path.dirname(exe), "python.exe")
        if os.path.isfile(sibling):
            return sibling
    return exe


def run_to_file(argv, env=None):
    """Run argv with stdout+stderr to a temp FILE (never a pipe), no console window, and
    return the output as UTF-8 text."""
    fd, path = tempfile.mkstemp(prefix="callrec-tray-", suffix=".out")
    try:
        with os.fdopen(fd, "wb") as f:
            try:
                winplatform.run(argv, stdin=subprocess.DEVNULL, stdout=f,
                                stderr=subprocess.STDOUT, env=env, close_fds=True)
            except OSError as e:
                return f"{argv[0]}: {e.strerror or e}"
        with open(path, "rb") as f:
            return f.read().decode("utf-8", "replace")
    finally:
        try:
            os.remove(path)
        except OSError:
            pass                  # still held by a child on Windows: the temp dir keeps it


class CliRunner:
    """runner(args) -> output of `python callrec_win.py args...`."""

    def __init__(self, cli=CLI, python=None, env=None):
        self.cli = cli
        self.python = python or console_python()
        self.env = env

    def argv(self, args):
        # -X utf8: the CLI's output is UTF-8 whatever the console code page
        return [self.python, "-X", "utf8", self.cli] + list(args)

    def __call__(self, args):
        out = run_to_file(self.argv(args), env=self.env)
        log.info("callrec %s -> %s", " ".join(args), out.strip().replace("\n", " | ")[:500])
        return out


def parse_dialog_output(text):
    """The dialog's last JSON line -> {"ok": bool, "label": str, "room": bool}."""
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            res = json.loads(line)
        except ValueError:
            break
        if isinstance(res, dict) and "ok" in res:
            return {"ok": bool(res.get("ok")), "label": str(res.get("label") or ""),
                    "room": bool(res.get("room"))}
        break
    raise DialogError(text.strip() or "the start dialog did not answer")


class DialogRunner:
    """dialog() -> the start dialog's answer, from tray_dialog.py in its own process.

    ponytail: a child process, because Tk and pystray each want to own the main thread;
    running both in one process hangs intermittently (PLAN §1)."""

    def __init__(self, dialog=DIALOG, python=None, env=None):
        self.dialog = dialog
        self.python = python or console_python()
        self.env = env

    def argv(self):
        return [self.python, "-X", "utf8", self.dialog]

    def __call__(self):
        if IS_NT:
            # Windows hands the foreground only to a process the foreground owner allows;
            # without this the dialog opens BEHIND the active window
            allow_set_foreground_any()
        return parse_dialog_output(run_to_file(self.argv(), env=self.env))


# --------------------------------------------------------------------------- volume

class PycawVolume:
    """Master volume of the default output device via pycaw (IAudioEndpointVolume).

    Windows never switches the output device, so the volume keys keep working; the menu
    still offers the Mac's header and buttons. COM is initialised on the CALLING thread
    (the loop thread for the menu, a worker for the buttons): comtypes on a thread nobody
    initialised fails with CO_E_NOTINITIALIZED.
    """

    def _with_endpoint(self, fn):
        import comtypes
        try:
            comtypes.CoInitialize()
            inited = True
        except OSError:            # already initialised differently on this thread: use it
            inited = False
        try:
            return self._call(fn)
        finally:
            if inited:
                comtypes.CoUninitialize()

    @staticmethod
    def _call(fn):
        # in its own frame: every COM pointer is released when this returns, BEFORE the
        # CoUninitialize above (releasing after it crashes comtypes)
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
        dev = AudioUtilities.GetSpeakers()
        if dev is None:
            return None
        ep = getattr(dev, "EndpointVolume", None)       # newer pycaw: an AudioDevice wrapper
        if ep is None:                                  # older pycaw: the raw IMMDevice
            from ctypes import POINTER, cast
            from comtypes import CLSCTX_ALL
            iface = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            ep = cast(iface, POINTER(IAudioEndpointVolume))
        return fn(ep)

    def get(self):
        try:
            return self._with_endpoint(lambda ep: float(ep.GetMasterVolumeLevelScalar()))
        except Exception as e:     # noqa: no pycaw, no device, COM error -> unreadable ("—")
            log.info("volume unreadable: %r", e)
            return None

    def set(self, level):
        def put(ep):
            ep.SetMasterVolumeLevelScalar(clamp01(level), None)
            return True
        try:
            return bool(self._with_endpoint(put))
        except Exception as e:     # noqa
            log.warning("volume not set: %r", e)
            return False


# --------------------------------------------------------------------------- Win32 helpers

MB_OK = 0x0
MB_ICONWARNING = 0x30
MB_ICONINFORMATION = 0x40
MB_SETFOREGROUND = 0x10000
MB_TOPMOST = 0x40000
MB_RIGHT = 0x80000
MB_RTLREADING = 0x100000

MFT_RIGHTORDER = 0x2000
MFT_RIGHTJUSTIFY = 0x4000
MFT_RTL = MFT_RIGHTORDER | MFT_RIGHTJUSTIFY
MIIM_SUBMENU = 0x4
MIIM_FTYPE = 0x100

ASFW_ANY = 0xFFFFFFFF
ERROR_ALREADY_EXISTS = 183
WM_APP = 0x8000
WM_TRAY_REFRESH = WM_APP + 0x43       # "rebuild the menu", posted to pystray's window


def message_box_flags(warning, rtl):
    flags = MB_OK | MB_TOPMOST | MB_SETFOREGROUND
    flags |= MB_ICONWARNING if warning else MB_ICONINFORMATION
    if rtl:
        flags |= MB_RTLREADING | MB_RIGHT
    return flags


def rtl_menu_type(ftype, rtl):
    """fType for a menu item: right-to-left order and justification on, or off."""
    return (ftype | MFT_RTL) if rtl else (ftype & ~MFT_RTL)


_USER32 = []


def _user32():
    if _USER32:
        return _USER32[0]
    import ctypes
    from ctypes import wintypes
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.MessageBoxW.argtypes = (wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT)
    u.MessageBoxW.restype = ctypes.c_int
    u.AllowSetForegroundWindow.argtypes = (wintypes.DWORD,)
    u.AllowSetForegroundWindow.restype = wintypes.BOOL
    u.GetMenuItemCount.argtypes = (wintypes.HMENU,)
    u.GetMenuItemCount.restype = ctypes.c_int
    u.GetMenuItemInfoW.argtypes = (wintypes.HMENU, wintypes.UINT, wintypes.BOOL,
                                   ctypes.POINTER(MENUITEMINFOW()))
    u.GetMenuItemInfoW.restype = wintypes.BOOL
    u.SetMenuItemInfoW.argtypes = (wintypes.HMENU, wintypes.UINT, wintypes.BOOL,
                                   ctypes.POINTER(MENUITEMINFOW()))
    u.SetMenuItemInfoW.restype = wintypes.BOOL
    u.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    u.PostMessageW.restype = wintypes.BOOL
    _USER32.append(u)
    return u


_MENUITEMINFOW = []


def MENUITEMINFOW():
    """The MENUITEMINFOW structure class (built on first use: ctypes.wintypes is Windows-only
    in spirit and this module must import anywhere)."""
    if not _MENUITEMINFOW:
        import ctypes
        from ctypes import wintypes

        class _MII(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("fMask", wintypes.UINT),
                        ("fType", wintypes.UINT), ("fState", wintypes.UINT),
                        ("wID", wintypes.UINT), ("hSubMenu", wintypes.HMENU),
                        ("hbmpChecked", wintypes.HBITMAP), ("hbmpUnchecked", wintypes.HBITMAP),
                        ("dwItemData", ctypes.c_size_t), ("dwTypeData", wintypes.LPWSTR),
                        ("cch", wintypes.UINT), ("hbmpItem", wintypes.HBITMAP)]
        _MENUITEMINFOW.append(_MII)
    return _MENUITEMINFOW[0]


def message_box(title, text, warning=False, rtl=False):
    """MessageBoxW on its own thread: modal for the box, never for the tray."""
    def show():
        try:
            _user32().MessageBoxW(None, text, title, message_box_flags(warning, rtl))
        except Exception:          # noqa
            log.exception("MessageBoxW failed")
    threading.Thread(target=show, name="alert", daemon=True).start()


def allow_set_foreground_any():
    try:
        _user32().AllowSetForegroundWindow(ASFW_ANY)
    except Exception:              # noqa: worst case the dialog opens behind
        log.exception("AllowSetForegroundWindow failed")


def single_instance(name=MUTEX_NAME):
    """A named mutex: the handle when we are the first tray, None when one already runs."""
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    k.CreateMutexW.restype = wintypes.HANDLE
    k.CloseHandle.argtypes = (wintypes.HANDLE,)
    h = k.CreateMutexW(None, False, name)
    if h and ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        k.CloseHandle(h)
        return None
    return h


def menu_item_types(hmenu, recurse=True):
    """[(position path, fType)] for every item of an HMENU and (recursively) its submenus.
    The test reads the RTL flags back with this."""
    import ctypes
    u = _user32()
    mii_cls = MENUITEMINFOW()
    out = []

    def walk(h, path):
        for i in range(max(0, u.GetMenuItemCount(h))):
            mii = mii_cls()
            mii.cbSize = ctypes.sizeof(mii_cls)
            mii.fMask = MIIM_FTYPE | MIIM_SUBMENU
            if not u.GetMenuItemInfoW(h, i, True, ctypes.byref(mii)):
                continue
            out.append((path + (i,), mii.fType))
            if recurse and mii.hSubMenu:
                walk(mii.hSubMenu, path + (i,))

    walk(hmenu, ())
    return out


def apply_rtl(hmenu, rtl):
    """Set (or clear) MFT_RIGHTORDER|MFT_RIGHTJUSTIFY on every item of an HMENU, submenus
    included. Returns how many items were updated."""
    import ctypes
    u = _user32()
    mii_cls = MENUITEMINFOW()
    changed = 0

    def walk(h):
        nonlocal changed
        for i in range(max(0, u.GetMenuItemCount(h))):
            mii = mii_cls()
            mii.cbSize = ctypes.sizeof(mii_cls)
            mii.fMask = MIIM_FTYPE | MIIM_SUBMENU
            if not u.GetMenuItemInfoW(h, i, True, ctypes.byref(mii)):
                log.warning("GetMenuItemInfoW failed: %d", ctypes.get_last_error())
                continue
            sub = mii.hSubMenu
            new = rtl_menu_type(mii.fType, rtl)
            if new != mii.fType:
                setter = mii_cls()
                setter.cbSize = ctypes.sizeof(mii_cls)
                setter.fMask = MIIM_FTYPE
                setter.fType = new
                if u.SetMenuItemInfoW(h, i, True, ctypes.byref(setter)):
                    changed += 1
                else:
                    log.warning("SetMenuItemInfoW failed: %d", ctypes.get_last_error())
            if sub:
                walk(sub)

    walk(hmenu)
    return changed


def taskbar_is_light():
    """Windows' light taskbar setting: the idle glyph is drawn dark on a light taskbar and
    light on a dark one (what a template image does for the Mac menu bar)."""
    if not IS_NT:
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "SystemUsesLightTheme")[0] == 1
    except OSError:
        return False


# --------------------------------------------------------------------------- icons

RED = (255, 59, 48, 255)          # systemRed
ORANGE = (255, 149, 0, 255)       # systemOrange
WHITE = (255, 255, 255, 255)
ICON_SIZE = 64


def _font(size):
    from PIL import ImageFont
    for name in ("segoeuib.ttf", "arialbd.ttf", "Arial Bold.ttf", "DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)      # Pillow >= 10.1
    except TypeError:
        return ImageFont.load_default()


def _waveform(draw, cx, cy, width, height, color, bar):
    heights = (0.35, 0.7, 1.0, 0.7, 0.35)
    gap = (width - bar * len(heights)) / (len(heights) - 1)
    for i, h in enumerate(heights):
        x0 = cx - width / 2 + i * (bar + gap)
        half = height * h / 2
        draw.rounded_rectangle([x0, cy - half, x0 + bar, cy + half], radius=bar / 2, fill=color)


def draw_icon(kind, badge=None, light_taskbar=False, size=ICON_SIZE):
    """The tray icon for a View, drawn with Pillow (4x supersampled, then downscaled)."""
    from PIL import Image, ImageDraw
    S = size * 4
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    pad = S * 0.06
    box = [pad, pad, S - pad, S - pad]
    c = S / 2
    if kind == ICON_IDLE:                                     # record.circle
        ink = (32, 32, 32, 255) if light_taskbar else (240, 240, 240, 255)
        d.ellipse(box, outline=ink, width=int(S * 0.08))
        r = S * 0.24
        d.ellipse([c - r, c - r, c + r, c + r], fill=ink)
    elif kind == ICON_PENDING:                                # waveform.circle, orange
        d.ellipse(box, fill=ORANGE)
        _waveform(d, c, c, S * 0.52, S * 0.5, WHITE, S * 0.07)
    elif kind == ICON_CALL:                                   # stop.circle.fill, red
        d.ellipse(box, fill=RED)
        h = S * 0.19
        d.rounded_rectangle([c - h, c - h, c + h, c + h], radius=S * 0.04, fill=WHITE)
    elif kind == ICON_ROOM:                                   # mic.circle.fill, red
        d.ellipse(box, fill=RED)
        w, top, bottom = S * 0.09, S * 0.24, S * 0.56
        d.rounded_rectangle([c - w, top, c + w, bottom], radius=w, fill=WHITE)
        arc = S * 0.17
        d.arc([c - arc, S * 0.36, c + arc, S * 0.66], start=0, end=180, fill=WHITE,
              width=int(S * 0.035))
        d.line([c, S * 0.66, c, S * 0.76], fill=WHITE, width=int(S * 0.035))
        d.line([c - S * 0.09, S * 0.76, c + S * 0.09, S * 0.76], fill=WHITE,
               width=int(S * 0.035))
    elif kind == ICON_TRANSCRIBING:                           # waveform, orange
        _waveform(d, c, c, S * 0.84, S * 0.8, ORANGE, S * 0.11)
    else:
        raise ValueError(f"unknown icon kind: {kind}")
    if badge is not None:
        text = str(badge) if badge < 10 else "9+"
        r = S * 0.23
        bx, by = S - r - S * 0.01, S - r - S * 0.01
        d.ellipse([bx - r, by - r, bx + r, by + r], fill=(28, 28, 30, 255), outline=WHITE,
                  width=int(S * 0.03))
        font = _font(int(S * (0.3 if len(text) == 1 else 0.24)))
        x0, y0, x1, y1 = d.textbbox((0, 0), text, font=font)
        d.text((bx - (x0 + x1) / 2, by - (y0 + y1) / 2), text, font=font, fill=WHITE)
    return img.resize((size, size), Image.LANCZOS)


# --------------------------------------------------------------------------- the shell

class TrayShell:
    """pystray glue: the icon, its menu, the threads. Windows only; nothing here is
    reached by the tests except through the pure helpers above."""

    def __init__(self, core, pystray):
        self.core = core
        self.pystray = pystray
        self._render_lock = threading.Lock()
        self._shown = None            # (kind, badge, light) of the image on screen
        self._stop = threading.Event()
        core.on_render = self.render
        core.on_menu = self.update_menu
        core.on_quit = self.quit
        self._items = ()
        self.refresh_items()
        view = core.view()
        light = taskbar_is_light()
        # ponytail: pystray evaluates a callable menu several times per build (visibility,
        # iteration, the default item); the model reads the volume over COM, so it is built
        # once per refresh and the menu returns that snapshot
        self.icon = make_icon_class(pystray, self)(
            APP_NAME, draw_icon(view.kind, view.badge, light), view.tooltip,
            pystray.Menu(lambda: self._items))
        self._shown = (view.kind, view.badge, light)

    # ------------------------------------------------------------ rendering
    def render(self, view):
        with self._render_lock:
            light = taskbar_is_light()
            key = (view.kind, view.badge, light)
            try:
                if key != self._shown:
                    self.icon.icon = draw_icon(view.kind, view.badge, light)
                    self._shown = key
                self.icon.title = view.tooltip
            except Exception:      # noqa: a failed redraw must not kill the worker
                log.exception("render failed")

    def update_menu(self):
        try:
            self.icon.update_menu()
        except Exception:          # noqa
            log.exception("update_menu failed")

    def rtl(self):
        return self.core.strings.rtl()

    # ------------------------------------------------------------ menu
    def refresh_items(self):
        """Re-read strings/settings and snapshot the menu model (loop thread only)."""
        self.core.strings.reload()
        self._items = tuple(self._convert(e) for e in self.core.menu_model())

    def _convert(self, e):
        p = self.pystray
        if e.separator:
            return p.Menu.SEPARATOR
        if e.submenu is not None:
            return p.MenuItem(e.text, p.Menu(*[self._convert(s) for s in e.submenu]))
        checked = None if e.checked is None else (lambda _item, v=bool(e.checked): v)
        return p.MenuItem(e.text, self._dispatch(e.action) if e.action else None,
                          checked=checked, enabled=e.enabled, default=e.default,
                          visible=e.visible)

    def _dispatch(self, fn):
        """Menu callbacks arrive on pystray's loop thread; the work goes to a worker so the
        icon keeps pumping messages while the CLI runs."""
        def action(icon, item):
            threading.Thread(target=self._safe(fn), name="tray-action", daemon=True).start()
        return action

    @staticmethod
    def _safe(fn):
        def run():
            try:
                fn()
            except Exception:      # noqa
                log.exception("tray action failed")
        return run

    # ------------------------------------------------------------ threads
    def setup(self, icon):
        icon.visible = True
        self._safe(self.core.launch)()
        threading.Thread(target=self._loop, args=(TICK_SECONDS, self.core.tick),
                         name="tray-tick", daemon=True).start()
        threading.Thread(target=self._loop, args=(POLL_SECONDS, self.core.poll),
                         name="tray-poll", daemon=True).start()

    def _loop(self, every, fn):
        while not self._stop.wait(every):
            self._safe(fn)()

    def run(self):
        self.icon.run(setup=self.setup)

    def quit(self):
        self._stop.set()
        self.icon.stop()


def make_icon_class(pystray, shell):
    """pystray.Icon with the menu built on the loop thread, deferred while the menu is open,
    rebuilt fresh at every right-click, and flagged right-to-left for Hebrew and Arabic.

    ponytail: pystray's win32 backend builds the HMENU in update_menu() (not at open) and
    DestroyMenu()s the old one -- from whatever thread calls it. The 5 s poll calling that
    while TrackPopupMenuEx shows the menu would destroy it under the user's cursor. So a
    call from another thread is posted to the loop thread, and while the menu is open the
    rebuild waits until it closes. Everything here leans on pystray internals (_hwnd,
    _menu_handle, _message_handlers, _on_notify); when they are missing it logs once and
    falls back to plain pystray behaviour.
    """
    base = pystray.Icon

    class TrayIcon(base):
        def __init__(self, *args, **kwargs):
            self._loop_ident = None
            self._menu_open = False
            self._menu_dirty = False
            self._internals_ok = True
            super().__init__(*args, **kwargs)
            handlers = getattr(self, "_message_handlers", None)
            if isinstance(handlers, dict):
                handlers[WM_TRAY_REFRESH] = self._on_tray_refresh
            else:
                self._internals_ok = False
                log.warning("pystray internals differ (no _message_handlers): menu updates "
                            "run on the calling thread, no RTL deferral")

        def _run(self, *args, **kwargs):
            self._loop_ident = threading.get_ident()
            return super()._run(*args, **kwargs)

        def _on_loop_thread(self):
            return self._loop_ident is None or threading.get_ident() == self._loop_ident

        def _update_menu(self):
            hwnd = getattr(self, "_hwnd", None)
            if self._internals_ok and hwnd and not self._on_loop_thread():
                try:
                    _user32().PostMessageW(hwnd, WM_TRAY_REFRESH, 0, 0)
                    return
                except Exception:      # noqa
                    log.exception("PostMessageW failed; rebuilding the menu here")
            if self._menu_open:
                self._menu_dirty = True
                return
            try:
                shell.refresh_items()
            except Exception:          # noqa: keep the previous menu rather than none
                log.exception("menu model failed")
            super()._update_menu()
            self._flag_rtl()

        def _flag_rtl(self):
            if not shell.rtl():
                return
            try:
                handle = getattr(self, "_menu_handle", None)
                if handle:
                    apply_rtl(handle[0], True)
            except Exception:          # noqa
                log.exception("could not flag the menu right-to-left")

        def _on_tray_refresh(self, wparam, lparam):
            self._update_menu()
            return 0

        def _on_notify(self, wparam, lparam):
            if lparam == 0x0205:      # WM_RBUTTONUP: re-read volume/settings at each open
                try:
                    self._update_menu()
                except Exception:      # noqa
                    log.exception("menu refresh before opening failed")
            self._menu_open = True
            try:
                return super()._on_notify(wparam, lparam)
            finally:
                self._menu_open = False
                if self._menu_dirty:
                    self._menu_dirty = False
                    self._update_menu()

    return TrayIcon


# --------------------------------------------------------------------------- main

def setup_logging(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    stream = open(path, "a", encoding="utf-8", newline="\n")
    h = logging.StreamHandler(stream)
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(threadName)s %(message)s"))
    root = logging.getLogger()
    root.addHandler(h)
    root.setLevel(logging.INFO)


def build_core(env=None):
    """The production TrayCore: real CLI, real dialog, MessageBoxW, os.startfile, pycaw."""
    env = os.environ if env is None else env
    cdir = calls_dir(env)
    strings = Strings(cdir, strings_candidates(env))
    return TrayCore(
        # status's loopback probe is for people reading it; the 5 s poll only counts lines
        runner=CliRunner(env=dict(env, CALLREC_STATUS_PROBE="0")), strings=strings,
        calls_dir_path=cdir,
        state_dir_path=state_dir(env), dialog=DialogRunner(env=dict(env)),
        alert=message_box, opener=_open_logged, volume=PycawVolume())


def _open_logged(path):
    try:
        winplatform.open_path(path)
    except OSError as e:
        log.warning("could not open %s: %s", path, e)


def main():
    if not IS_NT:
        sys.stderr.write("tray.py is the Windows tray app; on the Mac use "
                         "FreeCallRecorder.app\n")
        return 2
    try:
        setup_logging(os.path.join(state_dir(), "callrec.tray.log"))
    except OSError:
        pass
    mutex = single_instance()
    if mutex is None:
        log.info("another tray is already running; exiting")
        return 0
    import pystray                 # Windows-only dependencies, imported only here
    core = build_core()
    shell = TrayShell(core, pystray)
    log.info("tray started")
    shell.run()
    log.info("tray stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
