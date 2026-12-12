#!/usr/bin/env python3
"""tray.py / tray_dialog.py: the CallRecBar.swift behaviour of the Windows tray (PARITY B01-B13,
E10-E14, C03).

TrayCore is driven with a fake CLI runner, a fake clock, a fake volume backend and recorded
alerts/opens, so this runs on the Mac without pystray. One class drives the core against the
REAL windows/callrec_win.py with the `file` audio backend (start, status, stop), and the
Win32 menu flags are read back from a real HMENU on Windows (skipped elsewhere).
"""

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import helpers  # noqa: E402
import winplatform as wp  # noqa: E402
import callrec_win  # noqa: E402
import tray  # noqa: E402
import tray_dialog  # noqa: E402

STRINGS_PATH = os.path.join(helpers.BIN, "callrec-strings.json")
with open(STRINGS_PATH, encoding="utf-8") as _f:
    STRINGS = json.load(_f)
UI = STRINGS["ui"]
ORDER = STRINGS["_order"]

# the tray logs refusals and COM failures; keep them out of the test output
tray.log.addHandler(logging.NullHandler())
tray.log.propagate = False

try:
    import PIL  # noqa: F401
    HAVE_PIL = True
except ImportError:
    HAVE_PIL = False


class FakeRunner:
    """runner(args): records argv; answers per subcommand (text or callable(args))."""

    def __init__(self, **outputs):
        self.calls = []
        self.outputs = {k.replace("_", "-"): v for k, v in outputs.items()}

    def __call__(self, args):
        self.calls.append(list(args))
        h = self.outputs.get(args[0], "")
        return h(args) if callable(h) else h

    def subcommands(self):
        return [c[0] for c in self.calls]


class FakeVolume:
    def __init__(self, level=0.5, fail=False):
        self.level, self.fail, self.sets = level, fail, []

    def get(self):
        if self.fail:
            raise OSError("COM says no")
        return self.level

    def set(self, level):
        self.sets.append(level)
        self.level = level
        return True


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def write_settings(calls, **values):
    os.makedirs(calls, exist_ok=True)
    with open(os.path.join(calls, "settings.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(values, f, ensure_ascii=False)


class CoreTestBase(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.tmp = helpers.TempRoot("callrec-tray-")
        self.root = self.tmp.path
        self.calls = os.path.join(self.root, "Calls")
        self.state = os.path.join(self.root, "state")
        os.makedirs(self.calls)
        os.makedirs(self.state)
        self.last = os.path.join(self.root, "home", ".callrec-last-project")
        os.makedirs(os.path.dirname(self.last))
        self.alerts, self.opened, self.views = [], [], []
        self.menu_updates = 0
        self.quits = 0
        self.dialog_answers = []

    def tearDown(self):
        self.tmp.cleanup()

    def alert(self, title, text, warning=False, rtl=False):
        self.alerts.append((title, text, warning, rtl))

    def on_menu(self):
        self.menu_updates += 1

    def on_quit(self):
        self.quits += 1

    def dialog(self):
        return self.dialog_answers.pop(0) if self.dialog_answers else {"ok": False}

    def core(self, runner=None, volume=None, clock=None, strings_path=STRINGS_PATH):
        self.strings = tray.Strings(self.calls, [strings_path])
        self.runner = runner or FakeRunner(status="idle\n")
        self.clock = clock or Clock()
        return tray.TrayCore(
            runner=self.runner, strings=self.strings, calls_dir_path=self.calls,
            state_dir_path=self.state, dialog=self.dialog, alert=self.alert,
            opener=self.opened.append, volume=volume or FakeVolume(),
            last_project=self.last, clock=self.clock, on_render=self.views.append,
            on_menu=self.on_menu, on_quit=self.on_quit)

    def fake_cli(self, mode="call", start_out=None, stop_out=None, pending_after_stop=1):
        """A FakeRunner that behaves like the CLI's state files: start writes callrec.current
        and meta.json, status reports it, stop clears it."""
        st = {"rec": None, "pending": 0}

        def start(args):
            if start_out is not None:
                return start_out
            room = "-r" in args
            d = os.path.join(self.calls, "2026-12-12_1000-" + args[-1])
            helpers.write_meta(d, label=args[-1], mode="room" if room else "call",
                               started_epoch=int(self.clock()))
            with open(os.path.join(self.state, "callrec.current"), "w", encoding="utf-8") as f:
                f.write(d + "\n")
            st["rec"] = d
            return f"recording ({'room' if room else 'call'}) → {d}\n"

        def status(args):
            lines = [f"recording → {st['rec']} (pid 4242)" if st["rec"] else "idle"]
            lines += [f"transcribing → call-{i} (pid {100 + i})" for i in range(st["pending"])]
            return "\n".join(lines) + "\n"

        def stop(args):
            if stop_out is not None:
                st["rec"] = None
                return stop_out
            d, st["rec"] = st["rec"], None
            st["pending"] = pending_after_stop
            os.remove(os.path.join(self.state, "callrec.current"))
            return (f"saved → {d}\ntranscribing in the background → {d}/transcript.txt\n"
                    f"  (watch: tail -f {d}/transcribe.log)\n")

        self.cli_state = st
        return FakeRunner(start=start, status=status, stop=stop)

    def tr(self, key, lang="en", **subs):
        s = UI[key][lang]
        for k, v in subs.items():
            s = s.replace("{" + k + "}", str(v))
        return s


# ---------------------------------------------------------------------------- B01 B02 B03 E10

class ToggleTest(CoreTestBase):
    def test_toggle(self):
        """B01: left click on idle -> dialog -> start; left click while recording -> stop."""
        core = self.core(runner=self.fake_cli())
        core.launch()
        self.assertEqual(core.state, tray.IDLE)
        self.dialog_answers.append({"ok": True, "label": "Acme Renewal", "room": False})
        self.assertTrue(core.click())
        self.assertEqual(core.state, tray.RECORDING)
        self.assertFalse(core.is_room)
        self.assertEqual(self.views[-1].kind, tray.ICON_CALL)
        self.runner.calls.clear()
        self.clock.t += 75
        self.assertTrue(core.click())
        self.assertEqual(core.state, tray.IDLE)
        self.assertEqual(self.runner.subcommands(), ["status", "stop", "status"])
        self.assertEqual(core.pending, 1)
        self.assertEqual(self.alerts, [])
        # a transcribing view was shown while `stop` ran
        self.assertIn(tray.ICON_TRANSCRIBING, [v.kind for v in self.views])

    def test_start_args(self):
        """B02/E11: dialog answer -> slug -> last-project file -> `start [-r] <name>`."""
        core = self.core(runner=self.fake_cli())
        self.dialog_answers.append({"ok": True, "label": "Acme Renewal", "room": False})
        core.click()
        self.assertEqual(self.runner.calls[:3],
                         [["status"], ["start", "acme-renewal"], ["status"]])
        self.assertEqual(helpers.read_bytes(self.last), b"acme-renewal")   # no newline, as Swift
        self.runner.calls.clear()
        core.click()                                                       # stop
        self.dialog_answers.append({"ok": True, "label": "Standup Q3.", "room": True})
        self.runner.calls.clear()
        core.click()
        self.assertEqual(self.runner.calls[1], ["start", "-r", "standup-q3"])
        self.assertTrue(core.is_room)
        self.assertEqual(self.views[-1].kind, tray.ICON_ROOM)
        self.assertEqual(helpers.read_text(self.last), "standup-q3")

    def test_start_cancel_and_empty_are_noops(self):
        core = self.core(runner=self.fake_cli())
        for answer in ({"ok": False}, {"ok": True, "label": "", "room": False},
                       {"ok": True, "label": "...", "room": True},
                       {"ok": True, "label": "!?", "room": False}, None):
            self.runner.calls.clear()
            self.dialog_answers.append(answer)
            core.click()
            self.assertEqual(self.runner.subcommands(), ["status"], answer)
            self.assertEqual(core.state, tray.IDLE)
        self.assertFalse(os.path.exists(self.last))
        self.assertEqual(self.alerts, [])

    def test_start_refused(self):
        """B03: optimistic recording state, then idle + "Recording failed" with the output."""
        out = ("No loopback device — the other side of the call would not be recorded.\n"
               "  or:   callrec start -r x   (in-person / mic-only, on purpose)\n")
        core = self.core(runner=self.fake_cli(start_out=out))
        self.dialog_answers.append({"ok": True, "label": "x", "room": False})
        core.click()
        kinds = [v.kind for v in self.views]
        self.assertIn(tray.ICON_CALL, kinds)                 # optimistic red dot first...
        self.assertEqual(kinds[-1], tray.ICON_IDLE)          # ...corrected to idle
        self.assertEqual(core.state, tray.IDLE)
        self.assertEqual(self.alerts, [(self.tr("recording_failed"), out.strip(), True, False)])
        self.assertNotIn(["status"], self.runner.calls[2:])  # no adopt after a refusal

    def test_no_audio_alert(self):
        """E10: stop -> "no audio recorded" -> "Recording failed" alert with the CLI text."""
        out = "no audio recorded (stopped immediately?) — nothing saved\n"
        core = self.core(runner=self.fake_cli(stop_out=out))
        self.dialog_answers.append({"ok": True, "label": "oops", "room": False})
        core.click()
        core.click()
        self.assertEqual(core.state, tray.IDLE)
        self.assertEqual(self.alerts, [(self.tr("recording_failed"), out.strip(), True, False)])

    def test_clicks_ignored_while_transcribing(self):
        """E10: a click while `stop` runs does nothing at all -- not even a status call."""
        core = self.core(runner=self.fake_cli())
        self.dialog_answers.append({"ok": True, "label": "a", "room": False})
        core.click()
        inner = []
        original_stop = self.runner.outputs["stop"]

        def stop_and_click(args):
            inner.append((core.state, core.click()))     # the user clicks again meanwhile
            return original_stop(args)

        self.runner.outputs["stop"] = stop_and_click
        core.click()
        self.assertEqual(inner, [(tray.TRANSCRIBING, False)])
        self.assertEqual(self.runner.subcommands().count("stop"), 1)
        self.runner.calls.clear()
        core.state = tray.TRANSCRIBING
        self.assertFalse(core.click())
        self.assertEqual(self.runner.calls, [])

    def test_click_ignored_while_dialog_open(self):
        """The Mac's start dialog is modal; a second click while ours is open is ignored."""
        core = self.core(runner=self.fake_cli())
        nested = []

        def dialog():
            nested.append(core.click())
            return {"ok": False}

        core.dialog = dialog
        core.click()
        self.assertEqual(nested, [False])


# ---------------------------------------------------------------------------- B04 B05 B06

class StateTest(CoreTestBase):
    def test_adopt_state(self):
        """B05: a recording started elsewhere is adopted with its true elapsed time and mode."""
        d = os.path.join(self.calls, "2026-12-12_1000-room")
        helpers.write_meta(d, mode="room", started_epoch=1000)
        with open(os.path.join(self.state, "callrec.current"), "w", encoding="utf-8") as f:
            f.write(d + "\n")
        runner = FakeRunner(status=f"recording → {d} (pid 42)\n")
        core = self.core(runner=runner, clock=Clock(1065.4))
        core.launch()
        self.assertEqual((core.state, core.is_room), (tray.RECORDING, True))
        self.assertEqual(self.views[-1], tray.View(tray.ICON_ROOM, None, "1:05"))
        self.clock.t += 60
        core.tick()
        self.assertEqual(self.views[-1].tooltip, "2:05")
        # adopting again while recording keeps the clock
        core.adopt_real_state()
        self.assertEqual(core.view().tooltip, "2:05")
        # the recorder went away (stopped from a terminal): back to idle
        runner.outputs["status"] = "idle\n"
        self.assertFalse(core.adopt_real_state())
        self.assertEqual(core.state, tray.IDLE)
        # status never moves us out of transcribing
        core.state = tray.TRANSCRIBING
        core.adopt_real_state()
        self.assertEqual(core.state, tray.TRANSCRIBING)

    def test_adopt_state_without_meta(self):
        """No callrec.current / unreadable meta: recording, call glyph, elapsed 0 (Swift)."""
        core = self.core(runner=FakeRunner(status="recording → ? (pid 9)\n"), clock=Clock(500))
        core.launch()
        self.assertEqual(core.view(), tray.View(tray.ICON_CALL, None, "0:00"))
        with open(os.path.join(self.state, "callrec.current"), "w", encoding="utf-8") as f:
            f.write(os.path.join(self.calls, "missing") + "\n")
        core.state = tray.IDLE
        core.adopt_real_state()
        self.assertEqual((core.is_room, core.view().tooltip), (False, "0:00"))

    def test_stale_status_is_not_recording(self):
        core = self.core(runner=FakeRunner(
            status="STALE pidfile: recorder died. run: callrec fix-audio\n"))
        core.launch()
        self.assertEqual(core.state, tray.IDLE)

    def test_pending_count(self):
        """B06: count lines starting "transcribing → "; CRLF and other lines ignored."""
        status = ("idle\r\ntranscribing → 2026-12-12_1000-a (pid 11)\r\n"
                  "stalled transcription → 2026-12-11_0900-b — re-run: callrec transcribe x\r\n"
                  "transcribing → 2026-12-12_1100-c (pid 12)\r\n"
                  "2 transcription(s) running in the background\r\n"
                  "  transcribing → indented does not count\r\n"
                  "output device → Speakers (loopback ok)\r\n")
        self.assertEqual(tray.count_pending(status), 2)
        runner = FakeRunner(status=status)
        core = self.core(runner=runner)
        core.poll()
        self.assertEqual(core.pending, 2)
        self.assertEqual(runner.calls, [["status"]])
        self.assertEqual(self.menu_updates, 1)              # the poll rebuilds the menu
        runner.outputs["status"] = "idle\n"
        core.poll()
        self.assertEqual(core.pending, 0)
        self.assertEqual(self.views[-1].kind, tray.ICON_IDLE)

    def test_badge_only_when_more_than_one(self):
        """E10: orange icon from 1 pending, the count only from 2; never while recording."""
        core = self.core()
        core.pending = 0
        self.assertEqual(core.view(), tray.View(tray.ICON_IDLE, None, self.tr("tooltip_record")))
        core.pending = 1
        self.assertEqual(core.view(), tray.View(tray.ICON_PENDING, None,
                                                self.tr("tooltip_pending", n=1)))
        core.pending = 3
        self.assertEqual(core.view(), tray.View(tray.ICON_PENDING, 3,
                                                self.tr("tooltip_pending", n=3)))
        core.state = tray.RECORDING
        self.assertIsNone(core.view().badge)
        core.state = tray.TRANSCRIBING
        self.assertEqual(core.view(), tray.View(tray.ICON_TRANSCRIBING, None, "…"))

    def test_render_states(self):
        """B04: five distinct looks; tooltips within the 127-UTF-16-unit szTip limit."""
        core = self.core(clock=Clock(10_000))
        core.started = 10_000 - 3725
        views = {}
        for state, room, pending in ((tray.IDLE, False, 0), (tray.IDLE, False, 1),
                                     (tray.IDLE, False, 2), (tray.RECORDING, False, 0),
                                     (tray.RECORDING, True, 0), (tray.TRANSCRIBING, False, 0)):
            core.state, core.is_room, core.pending = state, room, pending
            views[(state, room, pending)] = core.view()
        self.assertEqual(views[(tray.RECORDING, False, 0)].tooltip, "62:05")   # %d:%02d
        kinds = {v.kind for v in views.values()}
        self.assertEqual(kinds, {tray.ICON_IDLE, tray.ICON_PENDING, tray.ICON_CALL,
                                 tray.ICON_ROOM, tray.ICON_TRANSCRIBING})
        for v in views.values():
            self.assertLessEqual(len(v.tooltip.encode("utf-16-le")) // 2, tray.TOOLTIP_MAX)
            self.assertTrue(v.tooltip)
        if not HAVE_PIL:
            self.skipTest("Pillow not installed: icon pixels not checked")
        images = {}
        for v in views.values():
            img = tray.draw_icon(v.kind, v.badge)
            self.assertEqual((img.size, img.mode), ((64, 64), "RGBA"))
            images[(v.kind, v.badge)] = img.tobytes()
        images[("idle-light", None)] = tray.draw_icon(tray.ICON_IDLE, None, True).tobytes()
        self.assertEqual(len(set(images.values())), len(images), "two states look the same")

        def share(kind, color, badge=None):
            px = tray.draw_icon(kind, badge).getdata()
            near = sum(1 for p in px if p[3] > 200 and all(abs(a - b) < 40
                                                          for a, b in zip(p[:3], color)))
            return near / len(px)
        red, orange = tray.RED[:3], tray.ORANGE[:3]
        for kind in (tray.ICON_CALL, tray.ICON_ROOM):
            self.assertGreater(share(kind, red), 0.3, kind)
            self.assertEqual(share(kind, orange), 0, kind)
        for kind in (tray.ICON_PENDING, tray.ICON_TRANSCRIBING):
            self.assertGreater(share(kind, orange), 0.1, kind)
            self.assertEqual(share(kind, red), 0, kind)
        self.assertEqual(share(tray.ICON_IDLE, red) + share(tray.ICON_IDLE, orange), 0)
        # the badge is drawn into the icon, and only changes the icon when it is shown
        self.assertNotEqual(tray.draw_icon(tray.ICON_PENDING, 2).tobytes(),
                            tray.draw_icon(tray.ICON_PENDING, 3).tobytes())
        self.assertNotEqual(tray.draw_icon(tray.ICON_PENDING, 12).tobytes(),
                            tray.draw_icon(tray.ICON_PENDING, None).tobytes())

    def test_tooltip_truncated_by_utf16_units(self):
        long = "😀" * 70                                   # 140 UTF-16 units
        cut = tray.utf16_truncate(long)
        self.assertEqual(len(cut), 63)                     # 126 units: no half surrogate pair
        self.assertEqual(tray.utf16_truncate("a" * 300), "a" * 127)
        path = os.path.join(self.root, "strings.json")
        data = json.loads(json.dumps(STRINGS))
        data["ui"]["tooltip_record"]["en"] = "x" * 400
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        core = self.core(strings_path=path)
        self.assertEqual(core.view().tooltip, "x" * 127)

    def test_fmt_elapsed(self):
        for secs, text in ((0, "0:00"), (59.9, "0:59"), (61, "1:01"), (3600, "60:00"),
                           (-3, "0:00")):
            self.assertEqual(tray.fmt_elapsed(secs), text)


# ---------------------------------------------------------------------------- B07 B08 B09 B13 C03

class MenuActionTest(CoreTestBase):
    def header(self, core):
        return core.menu_model()[1]

    def test_volume_menu(self):
        """B07/C03: header "Speaker volume: N%" (half-up rounding, "—" when unreadable);
        up/down = ±0.0625 relative, clamped, 0.5 base when unreadable (setvol)."""
        vol = FakeVolume(0.125)
        core = self.core(volume=vol)
        h = self.header(core)
        self.assertEqual((h.text, h.enabled), (self.tr("speaker_volume", pct="13%"), False))
        self.assertEqual(core.volume_up(), 0.1875)
        self.assertEqual(self.menu_updates, 1)
        self.assertEqual(self.header(core).text, self.tr("speaker_volume", pct="19%"))
        self.assertEqual(core.volume_down(), 0.125)
        vol.level = 0.98
        self.assertEqual(core.volume_up(), 1.0)
        vol.level = 0.03
        self.assertEqual(core.volume_down(), 0.0)
        self.assertEqual(self.header(core).text, self.tr("speaker_volume", pct="0%"))
        vol.level = None
        self.assertEqual(self.header(core).text, self.tr("speaker_volume", pct="—"))
        self.assertEqual(core.volume_up(), 0.5625)
        vol.level, vol.fail = 0.5, True
        self.assertEqual(self.header(core).text, self.tr("speaker_volume", pct="—"))
        self.assertEqual(core.volume_down(), 0.4375)
        vol.fail = False
        for bogus in (1.5, -0.1, "0.5", True):
            vol.level = bogus
            self.assertEqual(self.header(core).text, self.tr("speaker_volume", pct="—"), bogus)
        # menu entries wired to the actions
        model = core.menu_model()
        self.assertEqual(model[2].action, core.volume_up)
        self.assertEqual(model[3].action, core.volume_down)

    @unittest.skipUnless(helpers.IS_NT, "pycaw volume is Windows-only")
    def test_pycaw_volume_reads_and_writes_back(self):
        try:
            import pycaw  # noqa: F401
        except ImportError:
            self.skipTest("pycaw not installed")
        v = tray.PycawVolume()
        level = v.get()
        if level is None:
            self.skipTest("no default output device on this machine")
        self.assertTrue(0.0 <= level <= 1.0)
        self.assertTrue(v.set(level))                     # unchanged level: nothing audible
        self.assertAlmostEqual(v.get(), level, places=3)

    def test_latest_pdf(self):
        """B08: newest folder (by name) that has analysis.pdf; none -> the calls folder."""
        core = self.core()
        core.open_latest_pdf()
        self.assertEqual(self.opened, [self.calls])
        for name, pdf in (("2026-01-01_1000-a", True), ("2026-02-01_0900-b", True),
                          ("2026-03-01_0800-c", False)):
            d = os.path.join(self.calls, name)
            os.makedirs(d)
            if pdf:
                with open(os.path.join(d, "analysis.pdf"), "wb") as f:
                    f.write(b"%PDF-")
        with open(os.path.join(self.calls, "zzz-INDEX.md"), "w") as f:
            f.write("not a folder")
        os.makedirs(os.path.join(self.calls, "2026-04-01_0800-d", "analysis.pdf"))  # a dir
        core.open_latest_pdf()
        self.assertEqual(self.opened[-1],
                         os.path.join(self.calls, "2026-02-01_0900-b", "analysis.pdf"))
        core.open_calls()
        self.assertEqual(self.opened[-1], self.calls)

    def test_fix_audio(self):
        """B09: `callrec fix-audio`, then an "Audio state reset" alert with its output."""
        out = "state cleared. output device → Speakers (Realtek(R) Audio)\n"
        runner = FakeRunner(fix_audio=out)
        core = self.core(runner=runner)
        core.fix_audio()
        self.assertEqual(runner.calls, [["fix-audio"]])
        self.assertEqual(self.alerts, [(self.tr("audio_reset"), out.strip(), False, False)])

    def test_menu_layout_and_quit(self):
        """B13 + the Mac menu order; the hidden default item is the left-click toggle."""
        core = self.core()
        model = core.menu_model()
        shape = [("---" if e.separator else e.text) for e in model]
        self.assertEqual(shape, [
            "FreeCallRecorder", self.tr("speaker_volume", pct="50%"), self.tr("volume_up"),
            self.tr("volume_down"), "---", self.tr("open_latest_pdf"), self.tr("open_calls"),
            self.tr("fix_audio"), "---", self.tr("settings"), "---", self.tr("quit")])
        default = [e for e in model if e.default]
        self.assertEqual(len(default), 1)
        self.assertFalse(default[0].visible)
        self.assertEqual(default[0].action, core.click)
        self.assertEqual(model[5].action, core.open_latest_pdf)
        self.assertEqual(model[6].action, core.open_calls)
        self.assertEqual(model[7].action, core.fix_audio)
        model[-1].action()
        self.assertEqual(self.quits, 1)
        self.assertEqual(self.runner.calls, [])          # quitting never stops a recording


# ---------------------------------------------------------------------------- B10 B11 B12 E12 E14

class SettingsTest(CoreTestBase):
    def settings_entry(self, core):
        return [e for e in core.menu_model() if e.text == core.strings.tr("settings")][0]

    def test_settings_menu(self):
        """B10: summary / interface / separator / call (Auto + separator first); native
        names in _order; tick on the current; a pick runs `callrec settings <flag> <code>`."""
        def write(args):
            data = tray.load_json(os.path.join(self.calls, "settings.json")) or {}
            data[args[1].replace("-", "_")] = args[2]
            write_settings(self.calls, **data)
            return f"{args[1]} → {args[2]}\n"

        runner = FakeRunner(settings=write)
        core = self.core(runner=runner)
        sub = self.settings_entry(core).submenu
        self.assertEqual([("---" if e.separator else e.text) for e in sub],
                         [self.tr("summary_language"), self.tr("interface_language"), "---",
                          self.tr("call_language")])
        natives = [STRINGS["_languages"][c]["native"] for c in ORDER]
        summary, interface, call = sub[0].submenu, sub[1].submenu, sub[3].submenu
        for menu in (summary, interface):
            self.assertEqual([e.text for e in menu], natives)
            self.assertEqual([e.checked for e in menu], [c == "en" for c in ORDER])
        self.assertEqual(call[0].text, self.tr("auto"))
        self.assertTrue(call[0].checked)
        self.assertTrue(call[1].separator)
        self.assertEqual([e.text for e in call[2:]], natives)
        self.assertFalse(any(e.checked for e in call[2:]))
        summary[ORDER.index("fr")].action()
        call[2 + ORDER.index("bn")].action()
        self.assertEqual(runner.calls, [["settings", "summary-language", "fr"],
                                        ["settings", "call-language", "bn"]])
        sub = self.settings_entry(core).submenu
        self.assertEqual([c for c, e in zip(ORDER, sub[0].submenu) if e.checked], ["fr"])
        self.assertFalse(sub[3].submenu[0].checked)
        self.assertEqual([c for c, e in zip(ORDER, sub[3].submenu[2:]) if e.checked], ["bn"])
        sub[3].submenu[0].action()
        self.assertEqual(runner.calls[-1], ["settings", "call-language", "auto"])
        self.assertEqual(self.menu_updates, 3)

    def test_setting_validation(self):
        """E14: settings read back validated against _order (fallback en / auto, as Swift);
        a pick outside _order (or "auto" outside the call language) never reaches the CLI."""
        write_settings(self.calls, summary_language="xx", interface_language=7,
                       call_language="Hebrew")
        runner = FakeRunner()
        core = self.core(runner=runner)
        s = core.strings
        self.assertEqual((s.setting("summary_language"), s.setting("interface_language"),
                          s.setting("call_language")), ("en", "en", "auto"))
        write_settings(self.calls, summary_language="he", call_language="auto")
        s.reload()
        self.assertEqual((s.setting("summary_language"), s.setting("call_language")),
                         ("he", "auto"))
        write_settings(self.calls, call_language="bn")
        s.reload()
        self.assertEqual(s.setting("call_language"), "bn")
        os.remove(os.path.join(self.calls, "settings.json"))
        s.reload()
        self.assertEqual((s.setting("summary_language"), s.setting("call_language")),
                         ("en", "auto"))
        with open(os.path.join(self.calls, "settings.json"), "w") as f:
            f.write("{broken")
        s.reload()
        self.assertEqual(s.setting("interface_language"), "en")
        for key, code in (("summary_language", "auto"), ("interface_language", "auto"),
                          ("summary_language", "xx"), ("call_language", "Hebrew"),
                          ("nonsense", "en"), ("summary_language", None)):
            self.assertFalse(core.pick_setting(key, code), (key, code))
        self.assertEqual(runner.calls, [])
        self.assertTrue(core.pick_setting("call_language", "auto"))
        self.assertTrue(core.pick_setting("interface_language", "hu"))
        self.assertEqual(runner.calls, [["settings", "call-language", "auto"],
                                        ["settings", "interface-language", "hu"]])

    def test_strings_fallback_chain(self):
        """B11: interface language, then English, then the key itself."""
        path = os.path.join(self.root, "strings.json")
        data = json.loads(json.dumps(STRINGS))
        del data["ui"]["quit"]["fr"]
        del data["ui"]["cancel"]
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        write_settings(self.calls, interface_language="fr")
        s = tray.Strings(self.calls, [os.path.join(self.root, "missing.json"), path])
        self.assertEqual(s.tr("quit"), UI["quit"]["en"])
        self.assertEqual(s.tr("cancel"), "cancel")
        self.assertEqual(s.tr("volume_up"), UI["volume_up"]["fr"])
        empty = tray.Strings(self.calls, [os.path.join(self.root, "missing.json")])
        self.assertEqual((empty.tr("quit"), empty.order, empty.native("he"), empty.rtl()),
                         ("quit", ["en"], "he", False))

    def test_strings_candidates(self):
        env = {"CALLREC_STRINGS": "/x/s.json"}
        self.assertEqual(tray.strings_candidates(env)[0], "/x/s.json")
        default = tray.strings_candidates({})
        self.assertEqual(default[0], os.path.join(os.path.dirname(tray.__file__),
                                                  "callrec-strings.json"))
        self.assertEqual(os.path.normcase(default[1]), os.path.normcase(STRINGS_PATH))
        self.assertEqual(tray.strings_candidates({"CALLREC_STRINGS": ""}), default)

    def test_strings_all_langs(self):
        """B11/D06: every key the tray and its dialog use has its own non-empty translation
        in all 27 languages of _order, placeholders filled, and the menu renders in each."""
        self.assertEqual(len(ORDER), 27)
        keys = tray.TRAY_KEYS + tray.DIALOG_KEYS
        core = self.core()
        for lang in ORDER:
            write_settings(self.calls, interface_language=lang)
            core.strings.reload()
            self.assertEqual(core.strings.setting("interface_language"), lang)
            for key in keys:
                self.assertTrue(UI[key].get(lang, "").strip(), f"{key} missing in {lang}")
                got = core.strings.tr(key, n=3, pct="50%")
                self.assertTrue(got.strip(), (key, lang))
                self.assertEqual(got, UI[key][lang].replace("{n}", "3").replace("{pct}", "50%"))
                self.assertNotRegex(got, r"\{(n|pct)\}", (key, lang))
            self.assertIn("3", core.strings.tr("tooltip_pending", n=3), lang)
            self.assertIn("50%", core.strings.tr("speaker_volume", pct="50%"), lang)
            self.assertTrue(core.strings.native(lang).strip())

            def walk(entries):
                for e in entries:
                    if e.separator:
                        continue
                    self.assertTrue(e.text.strip(), (lang, e))
                    walk(e.submenu or [])
            walk(core.menu_model())
            cfg = tray_dialog.config(core.strings, self.last)
            for k in ("title", "message", "hint", "in_person", "start", "cancel"):
                self.assertTrue(cfg[k].strip(), (lang, k))

    def test_keys_used_are_declared(self):
        """Every tr("...") in tray.py / tray_dialog.py is in TRAY_KEYS/DIALOG_KEYS, so the
        all-languages test above really covers what the tray shows."""
        used = set()
        for name in ("tray.py", "tray_dialog.py"):
            text = helpers.read_text(os.path.join(helpers.WIN, name))
            used |= set(re.findall(r'\btr\("(\w+)"', text))
        self.assertTrue(used)
        self.assertLessEqual(used, set(tray.TRAY_KEYS) | set(tray.DIALOG_KEYS))
        tray_text = helpers.read_text(os.path.join(helpers.WIN, "tray.py"))
        for key in tray.TRAY_KEYS:
            self.assertIn(f'"{key}"', tray_text.split("TRAY_KEYS = ", 1)[1].split(
                "DIALOG_KEYS", 1)[1], key)

    def test_rtl_flag(self):
        """B12: right-to-left decision from _languages[interface].rtl; Win32 flags."""
        core = self.core()
        for lang in ORDER:
            write_settings(self.calls, interface_language=lang)
            core.strings.reload()
            self.assertEqual(core.strings.rtl(), lang in ("he", "ar"), lang)
        write_settings(self.calls, interface_language="he")
        core.strings.reload()
        core.fix_audio()
        self.assertTrue(self.alerts[-1][3], "alerts are right-to-left in Hebrew")
        self.assertEqual(tray.rtl_menu_type(0, True), tray.MFT_RTL)
        self.assertEqual(tray.rtl_menu_type(0x800 | tray.MFT_RTL, False), 0x800)
        self.assertEqual(tray.rtl_menu_type(0x200, True), 0x200 | 0x2000 | 0x4000)
        flags = tray.message_box_flags(warning=True, rtl=True)
        for bit in (tray.MB_TOPMOST, tray.MB_SETFOREGROUND, tray.MB_ICONWARNING,
                    tray.MB_RTLREADING, tray.MB_RIGHT):
            self.assertTrue(flags & bit, hex(bit))
        flags = tray.message_box_flags(warning=False, rtl=False)
        self.assertEqual(flags & (tray.MB_RTLREADING | tray.MB_RIGHT), 0)
        self.assertTrue(flags & tray.MB_ICONINFORMATION and flags & tray.MB_TOPMOST
                        and flags & tray.MB_SETFOREGROUND)

    @unittest.skipUnless(helpers.IS_NT, "reads real HMENU flags; Windows only")
    def test_rtl_flag_real_hmenu(self):
        """B12 on Windows: MFT_RIGHTORDER|MFT_RIGHTJUSTIFY set on every item of a real
        popup menu (submenu items included), read back with GetMenuItemInfoW."""
        import ctypes
        from ctypes import wintypes
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.CreatePopupMenu.restype = wintypes.HMENU
        u.AppendMenuW.argtypes = (wintypes.HMENU, wintypes.UINT, ctypes.c_size_t,
                                  wintypes.LPCWSTR)
        u.DestroyMenu.argtypes = (wintypes.HMENU,)
        sub = u.CreatePopupMenu()
        u.AppendMenuW(sub, 0, 10, "עברית")
        u.AppendMenuW(sub, 0, 11, "English")
        top = u.CreatePopupMenu()
        u.AppendMenuW(top, 0, 1, "יציאה מ-FreeCallRecorder")
        u.AppendMenuW(top, 0x800, 0, None)                       # MF_SEPARATOR
        u.AppendMenuW(top, 0x10, sub, "הגדרות")                  # MF_POPUP
        try:
            self.assertEqual(tray.apply_rtl(top, True), 5)
            types = tray.menu_item_types(top)
            self.assertEqual(len(types), 5)
            for path, ftype in types:
                self.assertEqual(ftype & tray.MFT_RTL, tray.MFT_RTL, path)
            self.assertEqual(types[1][1] & 0x800, 0x800)          # still a separator
            tray.apply_rtl(top, False)
            self.assertTrue(all(t & tray.MFT_RTL == 0 for _, t in tray.menu_item_types(top)))
        finally:
            u.DestroyMenu(top)

    @unittest.skipUnless(helpers.IS_NT, "pystray's win32 backend; Windows only")
    def test_rtl_flag_pystray_menu(self):
        """B12 through pystray itself: the HMENU it builds in update_menu() carries the RTL
        flags in Hebrew and not in English."""
        try:
            import pystray
            import PIL  # noqa: F401
        except ImportError:
            self.skipTest("pystray/Pillow not installed")
        write_settings(self.calls, interface_language="he")
        core = self.core()
        shell = tray.TrayShell(core, pystray)
        shell.icon._update_menu()
        types = tray.menu_item_types(shell.icon._menu_handle[0])
        self.assertGreater(len(types), 30)                     # top level + 3 x 27 languages
        self.assertTrue(all(t & tray.MFT_RTL == tray.MFT_RTL for _, t in types))
        write_settings(self.calls, interface_language="en")
        shell.icon._update_menu()
        types = tray.menu_item_types(shell.icon._menu_handle[0])
        self.assertTrue(all(t & tray.MFT_RTL == 0 for _, t in types))

    def test_interface_change(self):
        """E12: an interface-language pick goes through the real CLI and re-renders at once:
        tooltip, menu and direction switch without waiting for the next poll."""
        env = helpers.base_env(self.root)
        env["CALLREC_DIR"] = self.calls
        runner = tray.CliRunner(env=env)
        core = self.core(runner=runner)
        self.assertTrue(core.pick_setting("interface_language", "he"))
        self.assertEqual(tray.load_json(os.path.join(self.calls, "settings.json")),
                         {"interface_language": "he"})
        self.assertEqual(self.views[-1].tooltip, self.tr("tooltip_record", "he"))
        self.assertEqual(self.menu_updates, 1)
        self.assertTrue(core.strings.rtl())
        self.assertEqual(core.menu_model()[-1].text, self.tr("quit", "he"))
        self.assertTrue(core.pick_setting("interface_language", "en"))
        self.assertEqual(self.views[-1].tooltip, self.tr("tooltip_record"))
        self.assertFalse(core.strings.rtl())


# ---------------------------------------------------------------------------- E11

class SlugTest(unittest.TestCase):
    def test_swift_slug(self):
        """E11: CallRecBar.swift slug() -- Unicode L/M/N plus - and _, lowercased, spaces
        -> '-', no '.', no trimming."""
        cases = {
            "Acme Renewal": "acme-renewal",
            "q3.": "q3",
            "-x-": "-x-",
            "İ": "i̇",                     # two scalars after lowercasing; the mark is M*
            "İstanbul Call": "i̇stanbul-call",
            "": "",
            "...": "",
            " a ": "-a-",
            "   ": "---",
            "a_b.c/d\\e": "a_bcde",
            "Tab\tHere": "tabhere",
            "Ünïcode 名前": "ünïcode-名前",
            "שיחה עם דנה": "שיחה-עם-דנה",
            "Café ²": "café-²",                   # superscript two is N*
            "émoji 🎉 ok": "émoji--ok",
            "ΟΔΟΣ": "οδος",                       # final sigma, as String.lowercased()
        }
        for raw, want in cases.items():
            self.assertEqual(tray.swift_slug(raw), want, repr(raw))

    def test_start_args(self):
        self.assertEqual(tray.start_args("x", False), ["start", "x"])
        self.assertEqual(tray.start_args("x", True), ["start", "-r", "x"])


# ---------------------------------------------------------------------------- E13 runner, dialog

FAKE_CLI = r'''
import os, stat, subprocess, sys
print("stdout_is_file=%s" % stat.S_ISREG(os.fstat(1).st_mode))
print("args=%s" % "|".join(sys.argv[1:]))
print("utf8=שלום →")
sys.stderr.write("on stderr\n")
sys.stdout.flush()
sys.stderr.flush()
# like the recorder `start` leaves behind: a child that inherits our stdout and lives on
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                         stdin=subprocess.DEVNULL, stdout=sys.stdout, stderr=sys.stderr)
print("grandchild=%d" % child.pid)
'''


class RunnerTest(CoreTestBase):
    def test_output_to_file(self):
        """E13: the CLI's stdout+stderr go to a regular FILE; a grandchild holding that
        handle (the recorder) does not make the tray wait; output decoded as UTF-8."""
        cli = os.path.join(self.root, "fake_cli.py")
        with open(cli, "w", encoding="utf-8", newline="\n") as f:
            f.write(FAKE_CLI)
        runner = tray.CliRunner(cli=cli, python=sys.executable)
        t = time.monotonic()
        out = runner(["start", "label with space"])
        elapsed = time.monotonic() - t
        m = re.search(r"grandchild=(\d+)", out)
        self.assertIsNotNone(m, out)
        try:
            self.assertLess(elapsed, 15, "the runner waited for the inherited handle")
            self.assertIn("stdout_is_file=True", out)
            self.assertIn("args=start|label with space", out)
            self.assertIn("utf8=שלום →", out)
            self.assertIn("on stderr", out)
        finally:
            wp.kill_tree(int(m.group(1)))

    def test_production_runner_skips_the_status_loopback_probe(self):
        """VERIFY F5: the 5 s status poll must not start a PortAudio probe each time."""
        env = {"CALLREC_DIR": os.path.join(self.root, "Calls"),
               "CALLREC_STATE": os.path.join(self.root, "state"), "PATH": os.defpath}
        core = tray.build_core(env)
        self.assertEqual(core.runner.env["CALLREC_STATUS_PROBE"], "0")
        self.assertNotIn("CALLREC_STATUS_PROBE", env)
        self.assertNotIn("CALLREC_STATUS_PROBE", core.dialog.env)

    def test_runner_argv_and_flags(self):
        """E13/E19: [python, -X utf8, callrec_win.py, ...] -- never callrec.cmd -- with
        stdin DEVNULL, stdout a file, stderr merged, CREATE_NO_WINDOW on Windows."""
        argv = tray.CliRunner(python="PY").argv(["settings", "interface-language", "he"])
        self.assertEqual(argv, ["PY", "-X", "utf8", tray.CLI, "settings",
                                "interface-language", "he"])
        self.assertEqual(os.path.basename(tray.CLI), "callrec_win.py")
        self.assertTrue(os.path.isfile(tray.CLI))
        self.assertFalse(any(a.lower().endswith((".cmd", ".bat")) for a in argv))
        seen = {}

        def fake_run(argv, **kw):
            seen.update(kw)
            kw["stdout"].write(b"ok\n")
            return subprocess.CompletedProcess(argv, 0)

        with mock.patch.object(wp, "IS_NT", True), mock.patch.object(wp.subprocess, "run",
                                                                     fake_run):
            self.assertEqual(tray.run_to_file(["x"]), "ok\n")
        self.assertTrue(seen["creationflags"] & wp.CREATE_NO_WINDOW)
        self.assertIs(seen["stdin"], subprocess.DEVNULL)
        self.assertIs(seen["stderr"], subprocess.STDOUT)
        self.assertNotEqual(seen["stdout"], subprocess.PIPE)
        self.assertTrue(hasattr(seen["stdout"], "fileno"))
        missing = os.path.join(self.root, "no-such-program")
        self.assertTrue(tray.run_to_file([missing]).startswith(missing + ": "))

    def test_console_python(self):
        d = os.path.join(self.root, "py")
        os.makedirs(d)
        w = os.path.join(d, "pythonw.exe")
        for n in ("pythonw.exe", "python.exe"):
            open(os.path.join(d, n), "w").close()
        self.assertEqual(tray.console_python(w), os.path.join(d, "python.exe"))
        os.remove(os.path.join(d, "python.exe"))
        self.assertEqual(tray.console_python(w), w)
        self.assertEqual(tray.console_python("/usr/bin/python3"), "/usr/bin/python3")

    def test_state_dir_matches_cli(self):
        """The tray reads callrec.current where the CLI writes it (CALLREC_STATE honoured)."""
        local = os.path.join(self.root, "Local")
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": local}), \
                mock.patch.object(callrec_win, "IS_NT", True):
            self.assertEqual(tray.state_dir({"LOCALAPPDATA": local}, is_nt=True),
                             callrec_win.default_state_dir())
        with mock.patch.object(callrec_win, "IS_NT", False):
            self.assertEqual(tray.state_dir({}, is_nt=False), callrec_win.default_state_dir())
        self.assertEqual(tray.state_dir({"CALLREC_STATE": "/s"}, is_nt=True), "/s")
        self.assertEqual(tray.state_dir({"CALLREC_STATE": ""}, is_nt=False), "/tmp")
        self.assertEqual(tray.calls_dir({"CALLREC_DIR": "/c"}), "/c")
        self.assertEqual(tray.calls_dir({"CALLREC_DIR": ""}),
                         os.path.join(os.path.expanduser("~"), "Calls"))

    def test_dialog_output_parsing(self):
        self.assertEqual(tray.parse_dialog_output('{"ok": true, "label": "x", "room": true}\n'),
                         {"ok": True, "label": "x", "room": True})
        self.assertEqual(tray.parse_dialog_output('noise\r\n{"ok": false}\r\n'),
                         {"ok": False, "label": "", "room": False})
        for bad in ("", "Traceback ...\nModuleNotFoundError: tkinter", "{broken"):
            with self.assertRaises(tray.DialogError):
                tray.parse_dialog_output(bad)

    def test_dialog_failure_alerts(self):
        core = self.core(runner=self.fake_cli())

        def broken():
            raise tray.DialogError("start dialog failed: TclError('no display')")
        core.dialog = broken
        core.click()
        self.assertEqual(self.alerts, [(self.tr("recording_failed"),
                                        "start dialog failed: TclError('no display')",
                                        True, False)])
        self.assertEqual(core.state, tray.IDLE)

    def test_dialog_runner_through_a_file(self):
        script = os.path.join(self.root, "fake_dialog.py")
        with open(script, "w", encoding="utf-8", newline="\n") as f:
            f.write("import json\nprint(json.dumps({'ok': True, 'label': 'Ünï', "
                    "'room': True}))\n")
        d = tray.DialogRunner(dialog=script, python=sys.executable)
        self.assertEqual(d.argv(), [sys.executable, "-X", "utf8", script])
        self.assertEqual(d(), {"ok": True, "label": "Ünï", "room": True})
        self.assertEqual(os.path.basename(tray.DIALOG), "tray_dialog.py")
        self.assertTrue(os.path.isfile(tray.DIALOG))

    def test_dialog_config(self):
        """B02: dialog texts in the interface language, prefill from the last project
        (trimmed), placeholder acme-renewal, RTL for Hebrew/Arabic; JSON result line."""
        with open(self.last, "w", encoding="utf-8") as f:
            f.write("  acme-q3\n")
        core = self.core()
        cfg = tray_dialog.config(core.strings, self.last)
        self.assertEqual(cfg, {
            "title": self.tr("record_which"), "message": self.tr("record_which"),
            "hint": self.tr("record_hint"), "in_person": self.tr("in_person"),
            "start": self.tr("start_recording"), "cancel": self.tr("cancel"),
            "placeholder": "acme-renewal", "prefill": "acme-q3", "rtl": False})
        write_settings(self.calls, interface_language="ar")
        core.strings.reload()
        cfg = tray_dialog.config(core.strings, os.path.join(self.root, "none"))
        self.assertEqual((cfg["prefill"], cfg["rtl"], cfg["start"]),
                         ("", True, self.tr("start_recording", "ar")))
        self.assertEqual(json.loads(tray_dialog.result_line(True, "שלום", True)),
                         {"ok": True, "label": "שלום", "room": True})
        self.assertEqual(json.loads(tray_dialog.result_line(False, "x", True)),
                         {"ok": False, "label": "", "room": False})
        self.assertTrue(tray_dialog.result_line(True, "שלום").isascii())


# ---------------------------------------------------------------------------- real CLI

WAVS = {}


def setUpModule():
    if not (helpers.real_tool("ffmpeg") and helpers.real_tool("ffprobe")):
        return
    d = helpers.TempRoot("callrec-tray-wavs-").path
    WAVS["dir"] = d
    WAVS["mic"] = helpers.ffmpeg_lavfi(os.path.join(d, "mic.wav"),
                                       "sine=frequency=440:sample_rate=48000", 48000, 1,
                                       seconds=8)
    WAVS["them"] = helpers.ffmpeg_lavfi(os.path.join(d, "them.wav"),
                                        "sine=frequency=1000:sample_rate=44100", 44100, 2,
                                        seconds=8)
    WAVS["empty"] = helpers.empty_wav(os.path.join(d, "empty.wav"))


def tearDownModule():
    if "dir" in WAVS:
        shutil.rmtree(WAVS["dir"], ignore_errors=True)


@unittest.skipUnless(helpers.real_tool("ffmpeg") and helpers.real_tool("ffprobe"),
                     "needs ffmpeg and ffprobe")
class RealCliTest(CoreTestBase):
    """The tray core driving the real windows/callrec_win.py (file audio backend)."""

    def setUp(self):
        super().setUp()
        models = os.path.join(self.root, "models")
        os.makedirs(models)
        for n in ("model.bin", "vad.bin"):
            with open(os.path.join(models, n), "wb") as f:
                f.write(b"x")
        self.env = helpers.base_env(self.root, tools=("whisper-cli",), on_path=False, extra={
            "CALLREC_DIR": self.calls, "CALLREC_STATE": self.state,
            "CALLREC_AUDIO_BACKEND": "file",
            "CALLREC_FAKE_MIC": WAVS["mic"], "CALLREC_FAKE_THEM": WAVS["them"],
            "CALLREC_FFMPEG": helpers.real_tool("ffmpeg"),
            "CALLREC_MODEL": os.path.join(models, "model.bin"),
            "CALLREC_VAD_MODEL": os.path.join(models, "vad.bin"),
            "CALLREC_NO_GIST": "1", "CALLREC_DETACH": "0", "CALLREC_NOTIFY": "0"})
        self.cli = tray.CliRunner(python=sys.executable, env=self.env)

    def tearDown(self):
        helpers.end_recorder(self.env)                # kills a recorder still running
        super().tearDown()

    def real_core(self, **env):
        if env:
            self.cli.env = dict(self.env, **env)
        return self.core(runner=self.cli, clock=time.time)

    def test_start_status_stop_through_core(self):
        core = self.real_core()
        core.launch()
        self.assertEqual((core.state, core.pending), (tray.IDLE, 0))
        self.dialog_answers.append({"ok": True, "label": "Tray Test", "room": False})
        self.assertTrue(core.click())
        self.assertEqual(core.state, tray.RECORDING, self.alerts)
        self.assertEqual(self.alerts, [])
        status = self.cli(["status"])
        self.assertTrue(status.startswith("recording → "), status)
        d = core.current_dir()
        self.assertRegex(os.path.basename(d), r"^\d{4}-\d\d-\d\d_\d{4}-tray-test$")
        self.assertIn(d, status)
        self.assertFalse(core.is_room)
        self.assertLessEqual(abs(core.started - time.time()), 3)
        self.assertEqual(helpers.read_text(self.last), "tray-test")
        time.sleep(2.5)
        # a fresh core (a relaunched tray) adopts the running recording and its elapsed time
        other = tray.TrayCore(self.cli, tray.Strings(self.calls, [STRINGS_PATH]), self.calls,
                              self.state, self.dialog, self.alert, self.opened.append,
                              FakeVolume())
        other.launch()
        self.assertEqual(other.state, tray.RECORDING)
        self.assertGreaterEqual(time.time() - other.started, 1)
        self.assertTrue(core.click())                 # stop
        self.assertEqual(core.state, tray.IDLE)
        self.assertEqual(self.alerts, [])
        self.assertEqual(self.cli(["status"]).splitlines()[0], "idle")
        self.assertTrue(os.path.isfile(os.path.join(d, "me.m4a")))
        self.assertTrue(os.path.isfile(os.path.join(d, "transcript.txt")))
        self.assertFalse(os.path.exists(os.path.join(self.state, "callrec.pid")))
        meta = tray.load_json(os.path.join(d, "meta.json"))
        self.assertEqual((meta["label"], meta["mode"]), ("tray-test", "call"))

    def test_room_mode_through_core(self):
        core = self.real_core()
        self.dialog_answers.append({"ok": True, "label": "Standup", "room": True})
        core.click()
        self.assertEqual((core.state, core.is_room), (tray.RECORDING, True))
        self.assertEqual(core.view().kind, tray.ICON_ROOM)
        time.sleep(1.5)
        core.click()
        d = [n for n in os.listdir(self.calls) if n.endswith("-standup")]
        self.assertEqual(len(d), 1)
        self.assertTrue(os.path.isfile(os.path.join(self.calls, d[0], "room.m4a")))

    def test_refused_start_alerts(self):
        core = self.real_core(CALLREC_FAKE_NO_LOOPBACK="1")
        self.dialog_answers.append({"ok": True, "label": "x", "room": False})
        core.click()
        self.assertEqual(core.state, tray.IDLE)
        self.assertEqual(len(self.alerts), 1)
        title, text, warning, _ = self.alerts[0]
        self.assertEqual((title, warning), (self.tr("recording_failed"), True))
        self.assertIn("No loopback device", text)

    def test_misclick_alerts_no_audio(self):
        core = self.real_core(CALLREC_FAKE_MIC=WAVS["empty"], CALLREC_FAKE_THEM="")
        self.dialog_answers.append({"ok": True, "label": "oops", "room": False})
        core.click()
        self.assertEqual(core.state, tray.RECORDING, self.alerts)
        time.sleep(1.0)
        core.click()
        self.assertEqual(core.state, tray.IDLE)
        self.assertEqual(len(self.alerts), 1)
        self.assertEqual(self.alerts[0][0], self.tr("recording_failed"))
        self.assertIn("no audio recorded", self.alerts[0][1])
        self.assertEqual([n for n in os.listdir(self.calls) if not n.startswith(".")
                          and n != "INDEX.md"], [])


if __name__ == "__main__":
    unittest.main()
