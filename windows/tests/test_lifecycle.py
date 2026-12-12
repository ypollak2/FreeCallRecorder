#!/usr/bin/env python3
"""start / stop / status / fix-audio of the Windows CLI, end to end, with the `file` backend.

The recorder (windows/recorder.py) streams short synthetic wavs in real time as if they were
the microphone and the loopback device, so this runs on the Mac and on windows-latest (no
sound devices) -- it never opens a real microphone. ffmpeg is real (encoders, ffprobe);
whisper-cli is a fake. Every run is in a temp CALLREC_DIR / CALLREC_STATE / HOME.

ponytail: `start` leaves a recorder running that inherits stdout; its output always goes to
a FILE, never a pipe (a pipe makes the caller hang until the recording ends).
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import helpers  # noqa: E402
import winplatform as wp  # noqa: E402
import callrec_win  # noqa: E402

WAVS = {}
TONE_AT = 2.0                   # seconds into them.wav where the 1 kHz tone starts


def setUpModule():
    if not (helpers.real_tool("ffmpeg") and helpers.real_tool("ffprobe")):
        return
    d = helpers.TempRoot("callrec-wavs-").path
    WAVS["dir"] = d
    WAVS["mic"] = helpers.ffmpeg_lavfi(os.path.join(d, "mic.wav"),
                                       "sine=frequency=440:sample_rate=48000", 48000, 1,
                                       seconds=8)
    WAVS["them"] = helpers.ffmpeg_lavfi(
        os.path.join(d, "them.wav"), "sine=frequency=1000:sample_rate=44100", 44100, 2,
        af=f"atrim=0:1,adelay={int(TONE_AT * 1000)}:all=1,apad=pad_dur=5")
    WAVS["silent"] = helpers.ffmpeg_lavfi(os.path.join(d, "silent.wav"),
                                          "anullsrc=r=48000:cl=mono", 48000, 1, seconds=8)
    WAVS["empty"] = helpers.empty_wav(os.path.join(d, "empty.wav"))


def tearDownModule():
    if "dir" in WAVS:
        shutil.rmtree(WAVS["dir"], ignore_errors=True)


def wait_for(cond, secs, step=0.1):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(step)
    return cond()


@unittest.skipUnless(helpers.real_tool("ffmpeg") and helpers.real_tool("ffprobe"),
                     "needs ffmpeg and ffprobe")
class LifecycleTest(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.tmp = helpers.TempRoot()
        self.root = self.tmp.path
        models = os.path.join(self.root, "models")
        os.makedirs(models)
        for n in ("model.bin", "vad.bin"):
            with open(os.path.join(models, n), "wb") as f:
                f.write(b"x")
        notify = os.path.join(self.root, "notify.py")
        shutil.copy(os.path.join(helpers.FAKES, "fake_log_call.py"), notify)
        self.env = helpers.base_env(self.root, tools=("whisper-cli",), on_path=False, extra={
            "CALLREC_AUDIO_BACKEND": "file",
            "CALLREC_FAKE_MIC": WAVS["mic"], "CALLREC_FAKE_THEM": WAVS["them"],
            "CALLREC_FFMPEG": helpers.real_tool("ffmpeg"),
            "CALLREC_MODEL": os.path.join(models, "model.bin"),
            "CALLREC_VAD_MODEL": os.path.join(models, "vad.bin"),
            "CALLREC_NO_GIST": "1", "CALLREC_DETACH": "0",
            # a detached transcription would otherwise put a real notification on screen
            "CALLREC_NOTIFY_CMD": json.dumps([sys.executable, notify]),
            "FAKE_CALL_LOG": os.path.join(self.root, "calls.log")})
        self.calls = self.env["CALLREC_DIR"]
        self.state = self.env["CALLREC_STATE"]
        self.others = []

    def tearDown(self):
        helpers.end_recorder(self.env)                  # kills a recorder still running
        for p in self.others:
            if p.poll() is None:
                p.kill()
                p.wait()
        for m in self.markers():
            pid = helpers.read_text(m).strip()
            if pid.isdigit():
                wait_for(lambda: not wp.pid_alive(int(pid)), 30)
        self.tmp.cleanup()

    # ------------------------------------------------------------------ helpers
    def markers(self):
        out = []
        if os.path.isdir(self.calls):
            for n in os.listdir(self.calls):
                m = os.path.join(self.calls, n, ".transcribing")
                if os.path.exists(m):
                    out.append(m)
        return out

    def cli(self, *args, **env):
        e = dict(self.env)
        e.update(env)
        return helpers.run_cli(list(args), e)

    def start(self, *args, **env):
        e = dict(self.env)
        e.update(env)
        rc, out, _ = helpers.run_cli(["start"] + list(args), e,
                                     stdout_file=os.path.join(self.root, "start.log"))
        return rc, out

    def recording_dir(self, out):
        m = re.match(r"recording \((call|room)\) → (.*)\n$", out)
        self.assertIsNotNone(m, out)
        return m.group(2)

    def recorder_pid(self):
        return int(helpers.read_text(os.path.join(self.state, "callrec.pid")).strip())

    def state_files(self):
        return sorted(n for n in os.listdir(self.state) if not n.startswith("callrec.recorder.log"))

    def record(self, secs, *args, **env):
        rc, out = self.start(*args, **env)
        self.assertEqual(rc, 0, out)
        d = self.recording_dir(out)
        time.sleep(secs)
        return d

    # ------------------------------------------------------------------ A01 A08 A10 C01
    def test_call_mode_two_tracks_on_one_clock(self):
        setout = os.path.join(self.root, "bin", "setout")
        if not helpers.IS_NT:
            shutil.copy(os.path.join(helpers.FAKES, "fake_log_call.py"), setout)
            os.chmod(setout, 0o755)
        gap = {"CALLREC_FAKE_THEM_GAP": "0.5:1.0"}     # loopback delivers nothing 0.5-1.5 s
        before = int(time.time())
        rc, out = self.start("Acme Q3", **gap)
        self.assertEqual(rc, 0, out)
        d = self.recording_dir(out)
        self.assertEqual(os.path.dirname(d), self.calls)
        self.assertRegex(os.path.basename(d), r"^\d{4}-\d{2}-\d{2}_\d{4}-acme-q3$")
        meta = json.loads(helpers.read_text(os.path.join(d, "meta.json")))
        self.assertEqual(list(meta), ["label", "mode", "tracks", "started_at", "started_epoch",
                                      "callrec_version", "gist"])
        self.assertEqual((meta["label"], meta["mode"], meta["callrec_version"], meta["gist"]),
                         ("acme-q3", "call", 2, ""))
        self.assertEqual(meta["tracks"], {"me": "me.m4a", "them": "them.m4a"})
        self.assertRegex(meta["started_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$")
        self.assertIsInstance(meta["started_epoch"], int)
        self.assertLessEqual(abs(meta["started_epoch"] - before), 5)
        self.assertEqual(helpers.read_text(os.path.join(self.state, "callrec.current")),
                         d + "\n")
        time.sleep(4.0)
        rc, out, err = self.cli("stop", **gap)
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.splitlines()[0], f"saved → {d}")
        self.assertIn(f"transcript → {os.path.join(d, 'transcript.txt')}", out)
        me, them = os.path.join(d, "me.m4a"), os.path.join(d, "them.m4a")
        dm, dt = helpers.probe_duration(me), helpers.probe_duration(them)
        self.assertIsNotNone(dm, "me.m4a is not a valid file (moov missing?)")
        self.assertIsNotNone(dt, "them.m4a is not a valid file (moov missing?)")
        self.assertGreater(dm, 3.5)
        self.assertLess(abs(dm - dt), 0.3, (dm, dt))
        on_me, on_them = helpers.onset(me), helpers.onset(them)
        self.assertLess(on_me, 0.1)
        # the whole point of the Aligner: a gap in loopback delivery must not move later audio
        self.assertLess(abs(on_them - TONE_AT), 0.05, on_them)
        self.assertLess(abs((on_them - on_me) - TONE_AT), 0.05, (on_me, on_them))
        meta = json.loads(helpers.read_text(os.path.join(d, "meta.json")))
        self.assertRegex(meta["ended_at"], r"^\d{4}-\d\d-\d\dT")
        self.assertGreaterEqual(meta["duration_seconds"], 3)
        self.assertEqual(self.state_files(), [])
        if not helpers.IS_NT:   # C01: start and stop never touch the output device
            log = os.path.join(self.root, "calls.log")
            seen = helpers.read_text(log) if os.path.exists(log) else ""
            self.assertNotIn('"tag": "setout"', seen)
            self.cli("status")      # ...while the fake is provably reachable (status reads it)
            self.assertIn('"tag": "setout"', helpers.read_text(log))

    # ------------------------------------------------------------------ A02 E08
    def test_room_mode(self):
        for flag in ("-r", "--room"):
            d = self.record(2.0, flag, "standup")
            self.assertRegex(os.path.basename(d), r"-standup(-\d+)?$")
            rc, out, err = self.cli("stop")
            self.assertEqual(rc, 0, err)
            self.assertEqual(sorted(n for n in os.listdir(d) if n.endswith(".m4a")),
                             ["room.m4a"])
            self.assertIsNotNone(helpers.probe_duration(os.path.join(d, "room.m4a")))
            meta = json.loads(helpers.read_text(os.path.join(d, "meta.json")))
            self.assertEqual((meta["mode"], meta["tracks"]), ("room", {"room": "room.m4a"}))
            self.assertIn("Room:", helpers.read_text(os.path.join(d, "transcript.txt")))

    def test_room_flag_only_counts_first(self):
        rc, out = self.start("label", "-r")
        self.assertEqual(rc, 0, out)
        self.assertTrue(out.startswith("recording (call) → "), out)
        self.assertTrue(out.rstrip().endswith("-label"), out)

    def test_default_label_and_collision_suffix(self):
        rc, out = self.start()
        d1 = self.recording_dir(out)
        self.assertTrue(d1.endswith("-call"), d1)
        helpers.end_recorder(self.env)
        rc, out = self.start("call")
        d2 = self.recording_dir(out)
        if os.path.basename(d2)[:15] == os.path.basename(d1)[:15]:   # same minute
            self.assertEqual(d2, d1 + "-2")

    # ------------------------------------------------------------------ A03 E20
    def test_double_start_is_refused(self):
        d = self.record(0.5, "first")
        rc, out = self.start("second")
        self.assertEqual((rc, out), (1, f"already recording: {d}\n"))
        self.assertEqual(len(os.listdir(self.calls)), 1)

    def test_stale_pidfile_is_ignored(self):
        with open(os.path.join(self.state, "callrec.pid"), "w") as f:
            f.write("999999\n")
        rc, out = self.start("after-crash")
        self.assertEqual(rc, 0, out)

    def test_reused_pid_is_never_ours(self):
        """A live unrelated process holding the recorded pid: not "already recording", not
        stopped, not killed by fix-audio."""
        stranger = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        self.others.append(stranger)
        with open(os.path.join(self.state, "callrec.pid"), "w") as f:
            f.write(f"{stranger.pid}\n")
        with open(os.path.join(self.state, "callrec.recorder.json"), "w") as f:
            json.dump({"pid": stranger.pid, "created": "some other process"}, f)
        d = helpers.make_call(self.calls, "2026-08-14_1000-old")
        with open(os.path.join(self.state, "callrec.current"), "w") as f:
            f.write(d + "\n")
        rc, out, _ = self.cli("status")
        self.assertEqual(out.splitlines()[0], "STALE pidfile: recorder died. run: callrec fix-audio")
        rc, out, err = self.cli("stop")
        self.assertEqual(rc, 0, err)
        self.assertIsNone(stranger.poll(), "stop killed an unrelated process")
        with open(os.path.join(self.state, "callrec.pid"), "w") as f:
            f.write(f"{stranger.pid}\n")
        with open(os.path.join(self.state, "callrec.recorder.json"), "w") as f:
            json.dump({"pid": stranger.pid, "created": "some other process"}, f)
        self.cli("fix-audio")
        time.sleep(0.5)
        self.assertIsNone(stranger.poll(), "fix-audio killed an unrelated process")
        rc, out = self.start("fresh")
        self.assertEqual(rc, 0, out)

    # ------------------------------------------------------------------ A06 A07
    def test_no_microphone(self):
        rc, out = self.start("x", CALLREC_FAKE_NO_MIC="1")
        self.assertEqual((rc, out), (1, "no microphone found\n"))
        self.assertEqual(os.listdir(self.calls), [])
        self.assertFalse(os.path.exists(os.path.join(self.state, "callrec.pid")))

    def test_no_loopback_refuses_call_mode_only(self):
        rc, out = self.start("Big Call", CALLREC_FAKE_NO_LOOPBACK="1")
        self.assertEqual(rc, 1)
        self.assertEqual(out.splitlines(), [
            "No loopback device — the other side of the call would not be recorded.",
            "  fix:  pick an output device in Settings → System → Sound "
            "(or set CALLREC_LOOPBACK_DEV)",
            "  or:   callrec start -r big-call   (in-person / mic-only, on purpose)"])
        self.assertEqual(os.listdir(self.calls), [])
        rc, out = self.start("-r", "big-call", CALLREC_FAKE_NO_LOOPBACK="1")
        self.assertEqual(rc, 0, out)

    # ------------------------------------------------------------------ A09
    def test_max_seconds_stops_the_recorder_by_itself(self):
        d = self.record(0, "captest", CALLREC_MAX_SECONDS="2")
        pid = self.recorder_pid()
        self.assertTrue(wait_for(lambda: not wp.pid_alive(pid), 20), "recorder ignored the cap")
        rc, out, _ = self.cli("status")
        self.assertEqual(out.splitlines()[0], "STALE pidfile: recorder died. run: callrec fix-audio")
        rc, out, err = self.cli("stop")
        self.assertEqual(rc, 0, err)
        for t in ("me", "them"):
            dur = helpers.probe_duration(os.path.join(d, t + ".m4a"))
            self.assertIsNotNone(dur)
            self.assertLess(abs(dur - 2.0), 0.3, (t, dur))

    # ------------------------------------------------------------------ A10 kill path
    def test_stop_kills_a_recorder_that_does_not_finish(self):
        """A recorder ignoring the stop flag is killed (tree) after ~10 s, and stop goes on."""
        d = helpers.make_call(self.calls, "2026-08-14_1000-hung")
        with open(os.path.join(d, "me.m4a"), "wb") as f:
            f.write(b"\0" * 2048)
        hung = wp.spawn_detached([sys.executable, "-c", "import time; time.sleep(120)"],
                                 os.path.join(self.root, "hung.log"))
        self.others.append(hung)
        with open(os.path.join(self.state, "callrec.pid"), "w") as f:
            f.write(f"{hung.pid}\n")
        wp.write_identity(os.path.join(self.state, "callrec.recorder.json"), hung.pid, dir=d)
        with open(os.path.join(self.state, "callrec.current"), "w") as f:
            f.write(d + "\n")
        t = time.monotonic()
        rc, out, err = self.cli("stop", CALLREC_NO_GIST="1", FAKE_WHISPER_FAIL="1")
        took = time.monotonic() - t
        self.assertEqual(out.splitlines()[0], f"saved → {d}")
        self.assertTrue(wait_for(lambda: hung.poll() is not None, 10), "not killed")
        self.assertGreater(took, 9)
        self.assertLess(took, 25)       # 10 s wait + kill + the rest of stop, not 20 s of waiting

    # ------------------------------------------------------------------ A11
    def test_misclick_leaves_nothing(self):
        d = self.record(1.0, "oops", CALLREC_FAKE_MIC=WAVS["empty"], CALLREC_FAKE_THEM="")
        rc, out, err = self.cli("stop")
        self.assertEqual((rc, out, err),
                         (0, "no audio recorded (stopped immediately?) — nothing saved\n", ""))
        self.assertFalse(os.path.exists(d))
        self.assertEqual(self.state_files(), [])

    def test_misclick_with_stray_files_is_left_alone(self):
        d = self.record(1.0, "oops", CALLREC_FAKE_MIC=WAVS["empty"], CALLREC_FAKE_THEM="")
        with open(os.path.join(d, "notes.txt"), "w") as f:
            f.write("mine\n")
        rc, out, err = self.cli("stop")
        self.assertEqual((rc, out, err),
                         (0, "", f"no audio recorded, but {d} has other files — leaving it alone\n"))
        self.assertTrue(os.path.exists(os.path.join(d, "notes.txt")))

    def test_stop_before_the_recorder_starts_records_nothing(self):
        with open(os.path.join(self.state, "callrec.stop"), "w") as f:
            f.write("stop\n")
        d = os.path.join(self.root, "rec")
        os.makedirs(d)
        import recorder
        env_saved = dict(os.environ)
        try:
            os.environ.update({k: v for k, v in self.env.items() if k.startswith("CALLREC_")})
            self.assertEqual(recorder.record("call", d, self.state, 10), 0)
        finally:
            os.environ.clear()
            os.environ.update(env_saved)
        self.assertEqual(os.listdir(d), [])

    # ------------------------------------------------------------------ A12 E01
    def test_stop_detaches_transcription(self):
        d = self.record(2.0, "detach")
        t = time.monotonic()
        rc, out, err = self.cli("stop", CALLREC_DETACH="")
        self.assertLess(time.monotonic() - t, 15)
        self.assertEqual(rc, 0, err)
        log = os.path.join(d, "transcribe.log")
        hint = (f"  (watch: Get-Content -Wait {log})" if helpers.IS_NT
                else f"  (watch: tail -f {log})")
        self.assertEqual(out.splitlines(), [
            f"saved → {d}",
            f"transcribing in the background → {os.path.join(d, 'transcript.txt')}", hint])
        marker = os.path.join(d, ".transcribing")
        transcript = os.path.join(d, "transcript.txt")
        # a job is either still visibly running or has already landed -- never neither
        self.assertTrue(os.path.exists(marker) or os.path.exists(transcript))
        self.assertTrue(wait_for(lambda: os.path.exists(transcript)
                                 and not os.path.exists(marker), 60), helpers.read_text(log))
        self.assertIn("transcript →", helpers.read_text(log))
        calls = [json.loads(x) for x in
                 helpers.read_text(os.path.join(self.root, "calls.log")).splitlines()]
        self.assertEqual([c["tag"] for c in calls], ["notify"])   # detached ⇒ notified
        self.assertEqual(calls[0]["argv"][1], os.path.basename(d))

    def test_stop_messages(self):
        rc, out, err = self.cli("stop")
        self.assertEqual((rc, out, err), (1, "", "not recording\n"))
        with open(os.path.join(self.state, "callrec.pid"), "w") as f:
            f.write("999999\n")
        rc, out, err = self.cli("stop")
        self.assertEqual((rc, out, err), (1, "", "no current recording directory\n"))
        self.assertFalse(os.path.exists(os.path.join(self.state, "callrec.pid")))

    # ------------------------------------------------------------------ A22 A23 E09
    def test_status_lines(self):
        rc, out, _ = self.cli("status")
        self.assertEqual(out.splitlines()[0], "idle")
        if not helpers.IS_NT:
            self.assertEqual(out, "idle\n")
        d = self.record(0.5, "status")
        pid = self.recorder_pid()
        rc, out, _ = self.cli("status")
        self.assertEqual(rc, 0)
        self.assertEqual(out.splitlines()[0], f"recording → {d} (pid {pid})")
        wp.kill_tree(pid)
        wait_for(lambda: not wp.pid_alive(pid), 10)
        rc, out, _ = self.cli("status")
        self.assertEqual(out.splitlines()[0], "STALE pidfile: recorder died. run: callrec fix-audio")
        if helpers.IS_NT:
            # the file backend's probe always has a (fake) loopback
            self.assertRegex(out.splitlines()[-1],
                             r"^output device → .* \(loopback ok: fake loopback \(them\.wav\)\)$")

    def test_fix_audio_leaves_a_live_recording_alone(self):
        """VERIFY F2: tray › Fix audio mid-call used to kill the recorder (both m4a files
        without a moov atom, no transcript, status idle). Now the call survives it."""
        d = self.record(2.0, "midcall")
        pid = self.recorder_pid()
        before = {n: helpers.read_bytes(os.path.join(self.state, n))
                  for n in ("callrec.pid", "callrec.current", "callrec.recorder.json")}
        rc, out, err = self.cli("fix-audio")
        self.assertEqual(rc, 0, err)
        lines = out.splitlines()
        self.assertEqual(lines[0], f"still recording → {d} (pid {pid}) "
                                   "— left running. to end it: callrec stop")
        if helpers.IS_NT:
            self.assertRegex(lines[1], r"^output device → .+$")
        else:
            self.assertEqual(lines[1], "output device → ?")
        self.assertEqual(len(lines), 2, out)
        time.sleep(1.0)
        self.assertTrue(wp.pid_alive(pid), "fix-audio killed a live recording")
        for n, b in before.items():
            self.assertEqual(helpers.read_bytes(os.path.join(self.state, n)), b, n)
        rc, out, _ = self.cli("status")
        self.assertEqual(out.splitlines()[0], f"recording → {d} (pid {pid})")
        time.sleep(1.0)
        rc, out, err = self.cli("stop")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.splitlines()[0], f"saved → {d}")
        for t in ("me", "them"):
            dur = helpers.probe_duration(os.path.join(d, t + ".m4a"))
            self.assertIsNotNone(dur, f"{t}.m4a is not a valid file (moov missing?)")
            self.assertGreater(dur, 3.0, (t, dur))
        transcript = helpers.read_text(os.path.join(d, "transcript.txt"))
        self.assertIn("Me:", transcript)
        self.assertIn("Them:", transcript)
        self.assertEqual(self.state_files(), [])

    def test_fix_audio_clears_a_dead_recorders_state(self):
        self.record(0.5, "crashed")
        pid = self.recorder_pid()
        wp.kill_tree(pid)
        self.assertTrue(wait_for(lambda: not wp.pid_alive(pid), 10))
        rc, out, err = self.cli("fix-audio")
        self.assertEqual(rc, 0, err)
        if helpers.IS_NT:
            self.assertRegex(out, r"^state cleared\. output device → .+\n$")
        else:
            self.assertEqual(out, "state cleared. output device → ?\n")
        self.assertEqual(self.state_files(), [])
        rc, out, _ = self.cli("status")
        self.assertEqual(out.splitlines()[0], "idle")

    # ------------------------------------------------------------------ E16 / PLAN 6.1
    def test_silent_mic_warning(self):
        d = self.record(3.0, "muted", CALLREC_FAKE_MIC=WAVS["silent"])
        rc, out, err = self.cli("stop")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.splitlines()[0], f"saved → {d}")
        self.assertIn("the microphone recorded only silence", err)
        self.assertNotIn("nothing was heard from the other side", err)

    def test_silent_far_side_warning(self):
        d = self.record(3.0, "deaf", CALLREC_FAKE_THEM="")
        rc, out, err = self.cli("stop")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.splitlines()[0], f"saved → {d}")
        self.assertIn("nothing was heard from the other side (them.m4a is silence)", err)
        self.assertNotIn("microphone recorded only silence", err)
        # them.m4a is still there, padded to the full length of the call
        dm = helpers.probe_duration(os.path.join(d, "me.m4a"))
        dt = helpers.probe_duration(os.path.join(d, "them.m4a"))
        self.assertLess(abs(dm - dt), 0.3)

    # ------------------------------------------------------------------ PLAN 6.2
    def test_recorder_error_still_leaves_playable_files(self):
        d = self.record(0, "crash", CALLREC_FAKE_FAIL_AFTER="1.5")
        pid = self.recorder_pid()
        self.assertTrue(wait_for(lambda: not wp.pid_alive(pid), 20))
        stats = json.loads(helpers.read_text(os.path.join(self.state, "callrec.stats.json")))
        self.assertIn("injected failure", stats["error"])
        self.assertIn("injected failure",
                      helpers.read_text(os.path.join(self.state, "callrec.recorder.log")))
        for t in ("me", "them"):
            dur = helpers.probe_duration(os.path.join(d, t + ".m4a"))
            self.assertIsNotNone(dur, f"{t}.m4a unreadable after a recorder error")
            self.assertLess(abs(dur - 1.5), 0.4, (t, dur))
        rc, out, err = self.cli("stop")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.splitlines()[0], f"saved → {d}")


class HasAudioRuleTest(unittest.TestCase):
    """PLAN 6.3: a track has audio iff > 1024 bytes AND real frames > 0 (size alone without
    stats); warnings come from the stats."""

    def setUp(self):
        self.tmp = helpers.TempRoot()
        self.big = os.path.join(self.tmp.path, "me.m4a")
        with open(self.big, "wb") as f:
            f.write(b"x" * 5000)
        self.small = os.path.join(self.tmp.path, "them.m4a")
        with open(self.small, "wb") as f:
            f.write(b"x" * 1024)

    def tearDown(self):
        self.tmp.cleanup()

    def test_rule(self):
        f = callrec_win.track_has_audio
        self.assertTrue(f(self.big, "me", None))
        self.assertFalse(f(self.small, "them", None))
        self.assertFalse(f(self.big, "me", {"tracks": {"me": {"real_frames": 0}}}))
        self.assertTrue(f(self.big, "me", {"tracks": {"me": {"real_frames": 9}}}))
        self.assertTrue(f(self.big, "me", {"tracks": {}}))      # track unknown: size decides
        self.assertFalse(f(os.path.join(self.tmp.path, "none.m4a"), "me", None))

    def test_warnings(self):
        w = callrec_win.capture_warnings
        self.assertEqual(w(None), [])
        self.assertEqual(w({"tracks": {"me": {"real_frames": 5}, "them": {"real_frames": 5}},
                            "mic_all_zero": False}), [])
        self.assertEqual(len(w({"tracks": {"them": {"real_frames": 0}},
                                "mic_all_zero": True})), 2)


if __name__ == "__main__":
    unittest.main(verbosity=1)
