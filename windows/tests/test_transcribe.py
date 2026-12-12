#!/usr/bin/env python3
"""`callrec transcribe` in the Windows CLI: whisper argv, language redo, marker, failures,
pipeline order, and the detached-run notification. Mirrors tests/e2e.sh's shim cases.

whisper-cli, ollama and claude are fakes (windows/tests/fakes) reached through
CALLREC_WHISPER_CMD / CALLREC_OLLAMA_CMD / CALLREC_CLAUDE_CMD on every platform; ffmpeg is the
real one (it converts the m4a tracks to 16 kHz wavs exactly as in production).
"""

import json
import os
import shutil
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import helpers  # noqa: E402

TRACKS = {}


def setUpModule():
    if not helpers.real_tool("ffmpeg"):
        return
    d = os.path.join(helpers.TempRoot("callrec-tracks-").path)
    TRACKS["dir"] = d
    for name, freq in (("me", 440), ("them", 880), ("room", 660)):
        TRACKS[name] = helpers.ffmpeg_lavfi(os.path.join(d, name + ".m4a"),
                                            f"sine=frequency={freq}:sample_rate=16000",
                                            16000, 1, seconds=2)


def tearDownModule():
    if "dir" in TRACKS:
        shutil.rmtree(TRACKS["dir"], ignore_errors=True)


@unittest.skipUnless(helpers.real_tool("ffmpeg"), "needs ffmpeg")
class TranscribeTest(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.tmp = helpers.TempRoot()
        self.root = self.tmp.path
        self.models = os.path.join(self.root, "models")
        os.makedirs(self.models)
        for n in ("model.bin", "vad.bin"):
            with open(os.path.join(self.models, n), "wb") as f:
                f.write(b"x")
        self.env = helpers.base_env(self.root, tools=("whisper-cli",), on_path=False, extra={
            "CALLREC_MODEL": os.path.join(self.models, "model.bin"),
            "CALLREC_VAD_MODEL": os.path.join(self.models, "vad.bin"),
            "CALLREC_NO_GIST": "1"})
        self.calls = self.env["CALLREC_DIR"]

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, name, tracks=("me", "them"), mode="call"):
        d = helpers.make_call(self.calls, name, mode=mode)
        for t in tracks:
            shutil.copy(TRACKS[t], os.path.join(d, t + ".m4a"))
        return d

    def run_cli(self, *args, **env):
        e = dict(self.env)
        e.update(env)
        return helpers.run_cli(list(args), e)

    def whisper_log(self, d):
        p = os.path.join(d, "whisper-calls.log")
        if not os.path.exists(p):
            return []
        return [json.loads(x) for x in helpers.read_text(p).splitlines()]

    def langs(self, d):
        return json.loads(helpers.read_text(os.path.join(d, "meta.json"))).get("languages")

    # ------------------------------------------------------------------ argv / files
    def test_whisper_argv_cwd_and_outputs(self):
        d = self.call("2026-08-14_1000-two-track")
        rc, out, err = self.run_cli("transcribe", d)
        self.assertEqual(rc, 0, err)
        log = self.whisper_log(d)
        self.assertEqual([e["argv"][-1] for e in log], ["me", "them"])
        for e, t in zip(log, ("me", "them")):
            self.assertEqual(e["argv"], ["-m", self.env["CALLREC_MODEL"], "--vad", "-vm",
                                         self.env["CALLREC_VAD_MODEL"], "-f", t + ".wav",
                                         "-l", "auto", "-oj", "-of", t])
            self.assertEqual(os.path.realpath(e["cwd"]), os.path.realpath(d))
            self.assertTrue(e["wav_exists"], "16 kHz wav must exist while whisper runs")
            self.assertFalse(any("http" in a for a in e["argv"]))       # D09: offline
        self.assertFalse(os.path.exists(os.path.join(d, "me.wav")))
        self.assertTrue(os.path.exists(os.path.join(d, "me.json")))
        txt = helpers.read_text(os.path.join(d, "transcript.txt"))
        self.assertEqual(txt, "[00:00:00] Me: Hello from my side of the call.\n"
                              "[00:00:06] Them: And this is the far side answering.\n")
        self.assertEqual(out.splitlines(), [
            "2 turns, 0 bleed segments dropped, languages: me=en, them=en",
            f"transcript → {os.path.join(d, 'transcript.txt')}",
            f"indexed → {os.path.join(self.calls, 'INDEX.md')}"])
        self.assertFalse(os.path.exists(os.path.join(d, ".transcribing")))

    def test_relative_model_path_is_made_absolute(self):
        d = self.call("2026-08-14_1001-rel", tracks=("room",), mode="room")
        e = dict(self.env, CALLREC_MODEL=os.path.join("models", "model.bin"))
        rc, out, err = helpers.run_cli(["transcribe", d], e, cwd=self.root)
        self.assertEqual(rc, 0, err)
        self.assertEqual(os.path.realpath(self.whisper_log(d)[0]["argv"][1]),
                         os.path.realpath(os.path.join(self.root, "models", "model.bin")))

    # ------------------------------------------------------------------ language redo (A14)
    def test_call_language_redoes_a_misdetected_side(self):
        d = self.call("2026-08-14_1410-hint", tracks=("them",))
        rc, out, err = self.run_cli("transcribe", d, CALLREC_CALL_LANG="bn",
                                    FAKE_WHISPER_DETECT="hi")
        self.assertEqual(rc, 0, err)
        self.assertEqual([e["lang"] for e in self.whisper_log(d)], ["auto", "bn"])
        self.assertEqual(self.whisper_log(d)[1]["argv"][-1], "them.bn")
        self.assertEqual(self.langs(d), {"them": "bn"})
        self.assertIn("them detected as hi — redoing it as bn", err)
        self.assertFalse(os.path.exists(os.path.join(d, "them.bn.json")))

    def test_english_is_never_overruled(self):
        d = self.call("2026-08-14_1411-hint-en", tracks=("them",))
        self.run_cli("transcribe", d, CALLREC_CALL_LANG="bn", FAKE_WHISPER_DETECT="en")
        self.assertEqual([e["lang"] for e in self.whisper_log(d)], ["auto"])

    def test_already_the_call_language_no_redo(self):
        d = self.call("2026-08-14_1412-hint-same", tracks=("them",))
        self.run_cli("transcribe", d, CALLREC_CALL_LANG="bn", FAKE_WHISPER_DETECT="bn")
        self.assertEqual([e["lang"] for e in self.whisper_log(d)], ["auto"])

    def test_call_language_ur_keeps_urdu(self):
        d = self.call("2026-08-14_1413-hint-ur", tracks=("them",))
        self.run_cli("transcribe", d, CALLREC_CALL_LANG="ur", FAKE_WHISPER_DETECT="ur")
        self.assertEqual(self.langs(d), {"them": "ur"})

    def test_call_language_from_settings(self):
        d = self.call("2026-08-14_1420-settings", tracks=("room",), mode="room")
        rc, _, err = self.run_cli("settings", "call-language", "bn")
        self.assertEqual(rc, 0, err)
        self.run_cli("transcribe", d, FAKE_WHISPER_DETECT="hi")
        self.assertEqual(self.langs(d), {"room": "bn"})

    def test_urdu_is_redone_as_hindi(self):
        d = self.call("2026-08-14_1400-urdu", tracks=("room",), mode="room")
        self.run_cli("transcribe", d, FAKE_WHISPER_DETECT="ur")
        self.assertEqual([e["lang"] for e in self.whisper_log(d)], ["auto", "hi"])
        self.assertEqual(self.langs(d), {"room": "hi"})

    def test_urdu_kept_when_asked(self):
        d = self.call("2026-08-14_1401-urdu-kept", tracks=("room",), mode="room")
        self.run_cli("transcribe", d, FAKE_WHISPER_DETECT="ur", CALLREC_URDU_AS_HINDI="0")
        self.assertEqual(self.langs(d), {"room": "ur"})

    def test_failed_redo_keeps_the_first_pass(self):
        d = self.call("2026-08-14_1402-urdu-redo-fails", tracks=("room",), mode="room")
        rc, out, err = self.run_cli("transcribe", d, FAKE_WHISPER_DETECT="ur",
                                    FAKE_WHISPER_FAIL_LANG="hi")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.langs(d), {"room": "ur"})
        self.assertIn("redo as hi failed on room — keeping the ur transcript", err)
        self.assertTrue(os.path.exists(os.path.join(d, "transcript.txt")))
        self.assertFalse(os.path.exists(os.path.join(d, "room.hi.json")))

    # ------------------------------------------------------------------ marker / failures (E02)
    def test_marker_holds_the_transcribing_pid_and_is_removed(self):
        d = self.call("2026-08-14_1500-marker", tracks=("room",), mode="room")
        rc, _, err = self.run_cli("transcribe", d)
        self.assertEqual(rc, 0, err)
        e = self.whisper_log(d)[0]
        self.assertEqual(e["marker"], str(e["ppid"]))
        self.assertFalse(os.path.exists(os.path.join(d, ".transcribing")))

    def test_whisper_failure_aborts_and_clears_marker(self):
        d = self.call("2026-08-14_1501-fail")
        rc, out, err = self.run_cli("transcribe", d, FAKE_WHISPER_FAIL="1")
        self.assertEqual((rc, err), (1, "whisper-cli failed on me\n"))
        self.assertFalse(os.path.exists(os.path.join(d, ".transcribing")))
        self.assertFalse(os.path.exists(os.path.join(d, "transcript.txt")))
        self.assertEqual(len(self.whisper_log(d)), 1)            # stopped at the first track

    def test_empty_track_is_skipped(self):
        d = self.call("2026-08-14_1502-half", tracks=("them",))
        open(os.path.join(d, "me.m4a"), "wb").close()
        rc, out, err = self.run_cli("transcribe", d)
        self.assertEqual(rc, 0, err)
        self.assertIn("skip me.m4a (empty)", err)
        self.assertEqual([e["argv"][-1] for e in self.whisper_log(d)], ["them"])

    def test_nothing_to_transcribe(self):
        d = self.call("2026-08-14_1503-empty", tracks=())
        with open(os.path.join(d, "me.m4a"), "wb") as f:
            f.write(b"x" * 1024)                                  # exactly 1024: still empty
        rc, out, err = self.run_cli("transcribe", d)
        self.assertEqual((rc, err), (1, f"skip me.m4a (empty)\nnothing to transcribe in {d}\n"))

    def test_messages_for_missing_things(self):
        d = self.call("2026-08-14_1504-missing", tracks=("room",), mode="room")
        rc, _, err = self.run_cli("transcribe", os.path.join(self.calls, "nope"))
        self.assertEqual((rc, err), (1, f"not a call directory: {os.path.join(self.calls, 'nope')}\n"))
        e = dict(self.env)
        e.pop("CALLREC_WHISPER_CMD")
        rc, _, err = helpers.run_cli(["transcribe", d], e)
        hint = "re-run install.ps1" if helpers.IS_NT else "brew install whisper-cpp"
        self.assertEqual((rc, err), (1, f"whisper-cli not found — {hint}\n"))
        missing = os.path.join(self.models, "missing.bin")
        rc, _, err = self.run_cli("transcribe", d, CALLREC_MODEL=missing)
        self.assertEqual((rc, err), (1, f"model not found: {missing}\n"))
        rc, _, err = self.run_cli("transcribe", d, CALLREC_VAD_MODEL=missing)
        hint = "re-run install.ps1" if helpers.IS_NT else "re-run install.sh"
        self.assertEqual((rc, err), (1, f"VAD model not found: {missing} — {hint}\n"))
        rc, _, err = self.run_cli("transcribe")
        self.assertEqual((rc, err), (1, "usage: callrec transcribe <call-dir>\n"))

    # ------------------------------------------------------------------ pipeline (A16)
    def pipeline_env(self, d):
        fakes = os.path.join(self.root, "fakes")
        os.makedirs(fakes)
        shutil.copy(os.path.join(helpers.FAKES, "fake_log_call.py"),
                    os.path.join(fakes, "render-pdf.py"))
        return {"CALLREC_NO_GIST": "", "CALLREC_NO_ANALYZE": "",
                "CALLREC_OLLAMA_CMD": json.dumps(helpers.fake_argv("fake_ollama.py")),
                "CALLREC_CLAUDE_CMD": json.dumps(helpers.fake_argv("fake_claude.py")),
                "CALLREC_RENDER_PDF": os.path.join(fakes, "render-pdf.py"),
                "FAKE_EVENTS": os.path.join(self.root, "events.log"),
                "FAKE_OLLAMA_OUT": "Shipping moves to Friday\n"}

    def test_pipeline_order_transcript_index_gist_analysis_pdf(self):
        d = self.call("2026-08-14_1600-pipeline")
        rc, out, err = self.run_cli("transcribe", d, **self.pipeline_env(d))
        self.assertEqual(rc, 0, err)
        events = [json.loads(x) for x in
                  helpers.read_text(os.path.join(self.root, "events.log")).splitlines()]
        self.assertEqual([e["tool"] for e in events][:3], ["whisper", "whisper", "ollama"])
        self.assertFalse(events[0]["index"])                 # first run: no index yet
        self.assertTrue(events[2]["index"])                  # indexed BEFORE the gist
        lines = out.splitlines()
        self.assertEqual([x.split(" →")[0] for x in lines[1:4]],
                         ["transcript", "indexed", "gist"])
        self.assertEqual(lines[3], "gist → Shipping moves to Friday")
        # the 2-turn stub transcript is under analyze-call's 400-character minimum
        self.assertIn("transcript too short to analyse", err)
        idx = helpers.read_text(os.path.join(self.calls, "INDEX.md"))
        self.assertIn("Shipping moves to Friday", idx)

    def test_pipeline_runs_analysis_then_pdf_last(self):
        d = self.call("2026-08-14_1601-pipeline")
        env = self.pipeline_env(d)
        # a transcript long enough to analyse: run the stages after merge directly, in the
        # order transcribe uses, via a merge stand-in that writes a long transcript
        long_merge = os.path.join(self.root, "fakes", "merge.py")
        with open(long_merge, "w", encoding="utf-8") as f:
            f.write("import sys\nout = sys.argv[sys.argv.index('--out') + 1]\n"
                    "open(out, 'w').write(''.join('[00:00:%02d] Me: line %d of a call that is "
                    "long enough to be worth analysing\\n' % (i, i) for i in range(10)))\n"
                    "print('10 turns')\n")
        env["CALLREC_MERGE"] = long_merge
        rc, out, err = self.run_cli("transcribe", d, **env)
        self.assertEqual(rc, 0, err)
        tools = [json.loads(x)["tool"] for x in
                 helpers.read_text(os.path.join(self.root, "events.log")).splitlines()]
        self.assertEqual(tools, ["whisper", "whisper", "ollama", "claude", "claude",
                                 "render-pdf"])
        self.assertIn("classified as WORK", err)
        idx = helpers.read_text(os.path.join(self.calls, "INDEX.md"))
        self.assertIn("· work · [analysis](2026-08-14_1601-pipeline/analysis.md)", idx)

    # ------------------------------------------------------------------ notification
    def notify_env(self):
        fake = os.path.join(self.root, "notify.py")
        shutil.copy(os.path.join(helpers.FAKES, "fake_log_call.py"), fake)
        return {"CALLREC_DETACHED": "1",
                "CALLREC_NOTIFY_CMD": json.dumps([sys.executable, fake]),
                "FAKE_CALL_LOG": os.path.join(self.root, "notify.log")}

    def notified(self):
        p = os.path.join(self.root, "notify.log")
        if not os.path.exists(p):
            return []
        return [json.loads(x)["argv"] for x in helpers.read_text(p).splitlines()]

    def test_detached_run_notifies_in_the_interface_language(self):
        d = self.call("2026-08-14_1700-notify")
        rc, _, err = self.run_cli("transcribe", d, **self.notify_env())
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.notified(), [["Transcript ready", "2026-08-14_1700-notify",
                                            "Turns: 2 · right-click the dot to open the summary"]])
        self.run_cli("settings", "interface-language", "fr")
        d2 = self.call("2026-08-14_1701-notify-fr")
        self.run_cli("transcribe", d2, **self.notify_env())
        strings = json.loads(helpers.read_text(os.path.join(helpers.BIN, "callrec-strings.json")))
        self.assertEqual(self.notified()[1][0], strings["ui"]["notif_transcript_ready"]["fr"])

    def test_pdf_ready_when_the_pdf_is_current(self):
        d = self.call("2026-08-14_1702-pdf")
        for n in ("analysis.md", "analysis.pdf"):
            with open(os.path.join(d, n), "w") as f:
                f.write("x")
        old = os.path.getmtime(os.path.join(d, "analysis.pdf")) - 100
        os.utime(os.path.join(d, "analysis.md"), (old, old))
        self.run_cli("transcribe", d, **self.notify_env())
        self.assertEqual(self.notified()[0][0], "Summary PDF ready")
        os.utime(os.path.join(d, "analysis.md"), (old + 200, old + 200))   # md newer: stale
        self.run_cli("transcribe", d, **self.notify_env())
        self.assertEqual(self.notified()[1][0], "Transcript ready")

    def test_quotes_and_backslashes_stripped_and_warning_prefixed(self):
        strings = json.loads(helpers.read_text(os.path.join(helpers.BIN, "callrec-strings.json")))
        strings["ui"]["notif_transcript_ready"]["en"] = 'Say "hi" \\ now'
        custom = os.path.join(self.root, "strings.json")
        with open(custom, "w", encoding="utf-8") as f:
            json.dump(strings, f, ensure_ascii=False)
        d = self.call("2026-08-14_1703-quotes")
        self.run_cli("transcribe", d, CALLREC_STRINGS=custom,
                     CALLREC_CAPTURE_WARNING="nothing was heard from the other side",
                     **self.notify_env())
        title, _, body = self.notified()[0]
        self.assertEqual(title, "Say hi  now")
        self.assertTrue(body.startswith("⚠ nothing was heard from the other side · Turns: 2"))

    def test_no_notification_unless_detached_and_enabled(self):
        d = self.call("2026-08-14_1704-quiet")
        env = self.notify_env()
        self.run_cli("transcribe", d, **dict(env, CALLREC_NOTIFY="0"))
        env.pop("CALLREC_DETACHED")
        self.run_cli("transcribe", d, **env)
        self.assertEqual(self.notified(), [])


if __name__ == "__main__":
    unittest.main(verbosity=1)
