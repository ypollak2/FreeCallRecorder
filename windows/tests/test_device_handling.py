#!/usr/bin/env python3
"""Windows device handling that can be checked without Windows: pycaw result shapes, the COM
thread, WASAPI re-open decisions (with a stand-in pyaudiowpatch module), the ffmpeg -t
argument, the Windows slug rule, and std streams that are None under pythonw.

Each test pins one defect found in review; the fakes model only the API surface the code
uses, so a test fails if the code goes back to the old behaviour.
"""

import io
import json
import os
import sys
import threading
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import helpers  # noqa: E402,F401  (puts windows/ on sys.path)
import callrec_win  # noqa: E402
import recorder  # noqa: E402
import winplatform as wp  # noqa: E402


class Named:
    def __init__(self, name):
        self.FriendlyName = name


class FriendlyNameTest(unittest.TestCase):
    def test_wrapped_device_is_used_directly(self):
        # newer pycaw: GetSpeakers() already returns AudioDevice; CreateDevice on it breaks
        def create(_):
            raise AttributeError("'AudioDevice' object has no attribute 'GetId'")
        self.assertEqual(wp.device_friendly_name(Named("Speakers (Realtek)"), create),
                         "Speakers (Realtek)")

    def test_raw_endpoint_goes_through_create_device(self):
        raw = object()
        seen = []

        def create(dev):
            seen.append(dev)
            return Named("Mic (USB)")
        self.assertEqual(wp.device_friendly_name(raw, create), "Mic (USB)")
        self.assertEqual(seen, [raw])

    def test_none_and_empty_are_unknown(self):
        self.assertEqual(wp.device_friendly_name(None, lambda d: Named("x")), "?")
        self.assertEqual(wp.device_friendly_name(Named(""), lambda d: Named("x")), "?")


class PycawThreadTest(unittest.TestCase):
    """_pycaw_name must run pycaw on its own thread, inside its own CoInitialize."""

    def fake_modules(self, co_init_error=None, speakers=None):
        log = []
        comtypes = types.ModuleType("comtypes")

        def co_init():
            log.append(("init", threading.get_ident()))
            if co_init_error:
                raise co_init_error

        def co_uninit():
            log.append(("uninit", threading.get_ident()))
        comtypes.CoInitialize = co_init
        comtypes.CoUninitialize = co_uninit

        class AudioUtilities:
            @staticmethod
            def GetSpeakers():
                log.append(("query", threading.get_ident()))
                return speakers

            @staticmethod
            def CreateDevice(dev):
                return Named("created")
        pycaw = types.ModuleType("pycaw")
        pycaw_pycaw = types.ModuleType("pycaw.pycaw")
        pycaw_pycaw.AudioUtilities = AudioUtilities
        pycaw.pycaw = pycaw_pycaw
        mods = {"comtypes": comtypes, "pycaw": pycaw, "pycaw.pycaw": pycaw_pycaw}
        return mods, log

    def test_query_runs_inside_its_own_apartment_on_another_thread(self):
        mods, log = self.fake_modules(speakers=Named("Headphones"))
        with mock.patch.dict(sys.modules, mods):
            self.assertEqual(wp._pycaw_name("GetSpeakers"), "Headphones")
        self.assertEqual([k for k, _ in log], ["init", "query", "uninit"])
        threads = {t for _, t in log}
        self.assertEqual(len(threads), 1)
        self.assertNotIn(threading.get_ident(), threads)

    def test_com_init_failure_is_unknown_not_a_crash(self):
        mods, log = self.fake_modules(co_init_error=OSError("RPC_E_CHANGED_MODE"),
                                      speakers=Named("Headphones"))
        with mock.patch.dict(sys.modules, mods):
            self.assertEqual(wp._pycaw_name("GetSpeakers"), "?")
        self.assertNotIn("query", [k for k, _ in log])

    def test_pycaw_missing_is_unknown(self):
        with mock.patch.dict(sys.modules, {"comtypes": None, "pycaw": None,
                                           "pycaw.pycaw": None}):
            self.assertEqual(wp._pycaw_name("GetSpeakers"), "?")


# --------------------------------------------------------------------------- WASAPI re-open

class FakeStream:
    def __init__(self, dev, raise_on_active=False):
        self.dev = dev
        self.active = False
        self.closed = False
        self.raise_on_active = raise_on_active

    def start_stream(self):
        self.active = True

    def stop_stream(self):
        self.active = False

    def close(self):
        self.closed = True

    def is_active(self):
        if self.raise_on_active:
            raise OSError(-9999, "Unanticipated host error")
        return self.active


class World:
    """What the fake PortAudio sees: which devices exist right now."""

    def __init__(self):
        self.mic = {"index": 1, "name": "Mic", "defaultSampleRate": 48000.0,
                    "maxInputChannels": 1}
        self.out = {"index": 2, "name": "Speakers", "isLoopbackDevice": False}
        self.loop = {"index": 3, "name": "Speakers [Loopback]", "defaultSampleRate": 48000.0,
                     "maxInputChannels": 2, "isLoopbackDevice": True}
        self.opened = []
        self.instances = 0


def fake_pyaudio(world):
    mod = types.ModuleType("pyaudiowpatch")
    mod.paWASAPI = 13
    mod.paInt16 = 8
    mod.paContinue = 0

    class PyAudio:
        def __init__(self):
            world.instances += 1

        def get_host_api_info_by_type(self, api):
            return {"defaultInputDevice": world.mic["index"] if world.mic else -1,
                    "defaultOutputDevice": world.out["index"]}

        def get_device_info_by_index(self, idx):
            for d in (world.mic, world.out, world.loop):
                if d and d["index"] == idx:
                    return d
            raise IOError("no such device")

        def get_loopback_device_info_generator(self):
            return iter([d for d in [world.loop] + getattr(world, "extra_loops", []) if d])

        def open(self, **kw):
            s = FakeStream(kw["input_device_index"])
            world.opened.append(s)
            return s

        def terminate(self):
            pass
    mod.PyAudio = PyAudio
    return mod


class WasapiReopenTest(unittest.TestCase):
    def setUp(self):
        self.world = World()
        self.names = {"in": "Mic", "out": "Speakers"}
        patches = [
            mock.patch.dict(sys.modules, {"pyaudiowpatch": fake_pyaudio(self.world)}),
            mock.patch.object(recorder.winplatform, "default_input_name",
                              lambda: self.names["in"]),
            mock.patch.object(recorder.winplatform, "default_output_name",
                              lambda: self.names["out"]),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.err = io.StringIO()
        p = mock.patch.object(sys, "stderr", self.err)
        p.start()
        self.addCleanup(p.stop)
        self.b = recorder.WasapiBackend("call", env={})
        self.b.WATCH_EVERY = 0          # every check() looks; the fake clock is real time
        self.b.formats()
        self.b.start(lambda *a: None, lambda *a: None)
        self.addCleanup(self.b.close)

    def test_healthy_streams_are_left_alone(self):
        for _ in range(3):
            self.b.check()
        self.assertEqual(self.b.reopened, 0)

    def test_missing_loopback_does_not_churn_the_mic(self):
        self.world.loop = None
        self.b.streams["them"].active = False        # loopback device vanished
        self.b.check()
        self.assertEqual(self.b.reopened, 1)
        self.assertEqual(self.b.unavailable, {"them"})
        mic = self.b.streams["me"]
        for _ in range(5):
            self.b.check()
        self.assertEqual(self.b.reopened, 1, "mic re-opened again although nothing changed")
        self.assertIs(self.b.streams["me"], mic)
        self.assertFalse(mic.closed)

    def test_default_change_retries_an_unavailable_track(self):
        self.world.loop = None
        self.b.streams["them"].active = False
        self.b.check()
        self.assertEqual(self.b.unavailable, {"them"})
        self.world.loop = {"index": 5, "name": "Headset [Loopback]",
                           "defaultSampleRate": 44100.0, "maxInputChannels": 2,
                           "isLoopbackDevice": True}
        self.world.out = {"index": 4, "name": "Headset", "isLoopbackDevice": False}
        self.names["out"] = "Headset"
        self.b.check()
        self.assertEqual(self.b.reopened, 2)
        self.assertEqual(self.b.unavailable, set())
        self.assertEqual(self.b.streams["them"].dev, 5)

    def test_is_active_raising_means_reopen_not_crash(self):
        self.b.streams["them"].raise_on_active = True
        self.b.check()                               # must not raise
        self.assertEqual(self.b.reopened, 1)
        self.assertIn("them", self.b.streams)


class LoopbackPinTest(unittest.TestCase):
    """CALLREC_LOOPBACK_DEV (A26): a substring of the output to loop back, instead of the default."""

    def setUp(self):
        self.world = World()
        self.world.extra_loops = [{"index": 5, "name": "Headset (USB) [Loopback]",
                                   "defaultSampleRate": 44100.0, "maxInputChannels": 2,
                                   "isLoopbackDevice": True}]
        self.names = {"in": "Mic", "out": "Speakers"}
        for p in (mock.patch.dict(sys.modules, {"pyaudiowpatch": fake_pyaudio(self.world)}),
                  mock.patch.object(recorder.winplatform, "default_input_name",
                                    lambda: self.names["in"]),
                  mock.patch.object(recorder.winplatform, "default_output_name",
                                    lambda: self.names["out"]),
                  mock.patch.object(sys, "stderr", io.StringIO())):
            p.start()
            self.addCleanup(p.stop)

    def test_default_output_without_the_variable(self):
        b = recorder.WasapiBackend("call", env={})
        self.assertEqual(b.probe()["loopback"], "Speakers [Loopback]")

    def test_variable_picks_the_matching_device_case_insensitively(self):
        b = recorder.WasapiBackend("call", env={"CALLREC_LOOPBACK_DEV": " headset "})
        self.assertEqual(b.probe(), {"mic": "Mic", "loopback": "Headset (USB) [Loopback]"})

    def test_no_match_means_no_loopback_not_the_default(self):
        b = recorder.WasapiBackend("call", env={"CALLREC_LOOPBACK_DEV": "hdmi"})
        self.assertIsNone(b.probe()["loopback"])

    def test_pinned_loopback_is_not_reopened_when_the_default_output_changes(self):
        b = recorder.WasapiBackend("call", env={"CALLREC_LOOPBACK_DEV": "headset"})
        b.WATCH_EVERY = 0
        b.formats()
        b.start(lambda *a: None, lambda *a: None)
        self.addCleanup(b.close)
        self.assertEqual(b.streams["them"].dev, 5)
        self.names["out"] = "Monitor"
        b.check()
        self.assertEqual(b.reopened, 0)


class StatusLoopbackTest(unittest.TestCase):
    """VERIFY F5 / A22: on Windows `status` reports the loopback `start` would record --
    ok (with the device) / missing (with start's fix hint) / unknown when it cannot probe.
    The probe is recorder.py --probe run in-process against the fake PortAudio, exactly
    what probe_devices() runs as a child and parses."""

    def setUp(self):
        self.world = World()
        self.mods = {"pyaudiowpatch": fake_pyaudio(self.world)}
        tmp = helpers.TempRoot("callrec-status-")
        self.addCleanup(tmp.cleanup)
        nothing = os.path.join(tmp.path, "absent")        # no calls, no pidfile: "idle"
        for p in (mock.patch.object(callrec_win, "IS_NT", True),
                  mock.patch.object(callrec_win, "DIR", nothing),
                  mock.patch.object(callrec_win, "PIDFILE", nothing),
                  mock.patch.object(callrec_win.winplatform, "default_output_name",
                                    lambda: "Speakers"),
                  mock.patch.object(recorder.winplatform, "default_input_name", lambda: "Mic"),
                  mock.patch.object(callrec_win, "probe_devices", self.probe),
                  mock.patch.dict(os.environ, {"CALLREC_AUDIO_BACKEND": "wasapi",
                                               "CALLREC_STATUS_PROBE": ""})):
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("CALLREC_LOOPBACK_DEV", None)
        self.calls = []

    def probe(self, mode, timeout=60):
        self.calls.append((mode, timeout))
        buf = io.StringIO()
        with mock.patch.dict(sys.modules, self.mods), mock.patch.object(sys, "stdout", buf):
            recorder.main(["--probe", "--mode", mode])
        return json.loads(buf.getvalue())

    def device_line(self):
        buf = io.StringIO()
        with mock.patch.object(sys, "stdout", buf):
            self.assertEqual(callrec_win.cmd_status([]), 0)
        lines = buf.getvalue().splitlines()
        self.assertEqual(lines[0], "idle")
        return lines[1:]

    def test_ok_names_the_device_it_would_record(self):
        self.assertEqual(self.device_line(),
                         ["output device → Speakers (loopback ok: Speakers [Loopback])"])
        self.assertEqual(self.calls, [("call", 15)])

    def test_missing_prints_start_fix_hint(self):
        self.world.loop = None
        self.assertEqual(self.device_line(), [
            "output device → Speakers (loopback missing)",
            "  ⚠ no loopback device — the other side of a call would not be recorded. fix: "
            "pick an output device in Settings → System → Sound (or set CALLREC_LOOPBACK_DEV)"])

    def test_pinned_device_absent_is_missing(self):
        os.environ["CALLREC_LOOPBACK_DEV"] = "hdmi"
        self.addCleanup(os.environ.pop, "CALLREC_LOOPBACK_DEV", None)
        self.assertEqual(self.device_line()[0], "output device → Speakers (loopback missing)")

    def test_no_pyaudiowpatch_is_unknown(self):
        self.mods = {"pyaudiowpatch": None}             # import raises ImportError
        self.assertEqual(self.device_line(), ["output device → Speakers (loopback unknown)"])

    def test_probe_timeout_or_crash_is_unknown_not_a_hang(self):
        def boom(*a, **kw):
            raise callrec_win.subprocess.TimeoutExpired(a[0], kw.get("timeout"))
        with mock.patch.object(callrec_win, "probe_devices", self.real_probe_devices), \
                mock.patch.object(callrec_win.winplatform, "run", boom):
            self.assertEqual(self.device_line(), ["output device → Speakers (loopback unknown)"])
        empty = types.SimpleNamespace(stdout=b"")          # recorder died before printing
        with mock.patch.object(callrec_win, "probe_devices", self.real_probe_devices), \
                mock.patch.object(callrec_win.winplatform, "run", lambda *a, **kw: empty):
            self.assertEqual(self.device_line(), ["output device → Speakers (loopback unknown)"])

    real_probe_devices = staticmethod(callrec_win.probe_devices)

    def test_tray_skips_the_probe(self):
        os.environ["CALLREC_STATUS_PROBE"] = "0"
        self.assertEqual(self.device_line(), ["output device → Speakers"])
        self.assertEqual(self.calls, [])

    def test_non_windows_status_is_unchanged(self):
        with mock.patch.object(callrec_win, "IS_NT", False), \
                mock.patch.object(callrec_win.shutil, "which", lambda n: None):
            self.assertEqual(self.device_line(), [])
        self.assertEqual(self.calls, [])


# --------------------------------------------------------------------------- small fixes

class SecondsArgTest(unittest.TestCase):
    def test_no_exponent(self):
        self.assertEqual(recorder.seconds_arg(1000000), "1000000")
        self.assertEqual(recorder.seconds_arg("14400"), "14400")
        self.assertEqual(recorder.seconds_arg(2.5), "2.5")
        argv = recorder.encoder_argv(["ffmpeg"], 48000, 2, 1e7, "me.m4a")
        self.assertEqual(argv[argv.index("-t") + 1], "10000000")


class WindowsSlugTest(unittest.TestCase):
    def test_trailing_dots_dropped_on_windows_only(self):
        with mock.patch.object(callrec_win.winplatform, "IS_NT", True):
            self.assertEqual(callrec_win.slug("Q3."), "q3")
            self.assertEqual(callrec_win.slug("a.-."), "a")
            self.assertEqual(callrec_win.slug("v1.2 final"), "v1.2-final")
        with mock.patch.object(callrec_win.winplatform, "IS_NT", False):
            self.assertEqual(callrec_win.slug("Q3."), "q3.")


class NoneStreamsTest(unittest.TestCase):
    def test_call_and_usage_survive_pythonw(self):
        with mock.patch.object(sys, "stdout", None), mock.patch.object(sys, "stderr", None):
            callrec_win.flush_std()
            self.assertEqual(callrec_win.usage(), 1)
            rc = callrec_win.call([sys.executable, "-c", "pass"])
        self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
