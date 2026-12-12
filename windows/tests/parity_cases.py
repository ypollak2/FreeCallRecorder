"""The CLI parity cases: one definition used by make_golden.py (runs bash bin/callrec on a Mac
and stores the result), the golden test (runs callrec_win.py anywhere, compares with the
stored result) and the differential test (runs both side by side on a Mac).

A case builds a fixture under a fresh root, runs one command, and records rc, stdout, stderr
and chosen files. Results are normalised so two runs in two temp roots compare equal: the root
becomes <ROOT>, path separators after it become "/", CRLF becomes LF, pids become PID.

ponytail: no case may run `start`, and none may let the bash CLI see ~/bin (setout would switch
the Mac's real audio output). The environment comes from helpers.base_env: PATH is a temp bin
dir + /usr/bin + /bin only.
"""

import base64
import os
import re
import shutil
import subprocess

import helpers

OLD = 1546333200          # 2019-01-01: older than any --older-than window
NEW = 4102444800          # 2100-01-01: never older


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    mode = "wb" if isinstance(data, bytes) else "w"
    kw = {} if isinstance(data, bytes) else {"encoding": "utf-8", "newline": "\n"}
    with open(path, mode, **kw) as f:
        f.write(data)


LONG_TRANSCRIPT = "\n".join(
    f"[00:00:{i:02d}] Me: line {i} of a call that is long enough to be worth analysing"
    for i in range(10)) + "\n"


def gist_transcript():
    """> 12000 bytes, mostly Hebrew, with the 12000-byte cut landing inside a character."""
    lines, size, i = [], 0, 0
    while size < 14000:
        line = f"[00:{i // 60:02d}:{i % 60:02d}] Them: שלום, נדבר על התקציב של הרבעון הבא {i}\n"
        lines.append(line)
        size += len(line.encode("utf-8"))
        i += 1
    data = "".join(lines).encode("utf-8")
    pad = 0
    # shift by ASCII until byte 12000 is a UTF-8 continuation byte: the cut splits a letter
    while ((b"x" * pad + data)[12000] & 0xC0) != 0x80:
        pad += 1
    return b"x" * pad + data


# --------------------------------------------------------------------------- fixtures

def fx_none(root, calls):
    pass


def fx_index_tree(root, calls):
    os.makedirs(calls, exist_ok=True)
    helpers.make_call(calls, "2026-08-14_1000-acme-diligence", duration=1800,
                      gist="Valuation set at forty million; follow-up Friday",
                      call_type="SALES")
    _write(os.path.join(calls, "2026-08-14_1000-acme-diligence", "analysis.md"), "# x\n")
    helpers.make_call(calls, "2026-08-14_1100-standup", mode="room", duration=13,
                      started_at="2026-08-14T11:00:00+01:00")
    helpers.make_call(calls, "2026-08-14_1200-long", duration=7322,
                      started_at="2026-08-14T12:00:00+01:00", label="Long one: שלום")
    helpers.make_call(calls, "2026-08-14_1300-nolabel", duration=None, label="",
                      started_at=None, mode=None)
    d = os.path.join(calls, "2026-08-14_1400-broken")
    _write(os.path.join(d, "meta.json"), "{not json")
    os.makedirs(os.path.join(calls, "2026-08-14_1500-nometa"), exist_ok=True)
    _write(os.path.join(calls, "stray-file.txt"), "not a call\n")
    _write(os.path.join(calls, "CLAUDE.md"), "layout\n")


def fx_prune(root, calls):
    os.makedirs(calls, exist_ok=True)
    old = helpers.make_call(calls, "2019-01-01_0900-ancient", epoch=OLD,
                            started_at="2019-01-01T09:00:00+00:00")
    _write(os.path.join(old, "me.m4a"), b"\x01" * 150000)
    _write(os.path.join(old, "them.m4a"), b"\x02" * 250000)
    _write(os.path.join(old, "me.wav"), b"\x03" * 100000)
    _write(os.path.join(old, "transcript.txt"), "[00:00:00] Me: old\n")
    old2 = helpers.make_call(calls, "2019-02-01_0900-old-room", mode="room", epoch=OLD + 2678400,
                             started_at="2019-02-01T09:00:00+00:00")
    _write(os.path.join(old2, "room.m4a"), b"\x04" * 50000)
    new = helpers.make_call(calls, "2100-01-01_0900-future", epoch=NEW,
                            started_at="2100-01-01T09:00:00+00:00")
    _write(os.path.join(new, "me.m4a"), b"\x05" * 1000)
    os.makedirs(os.path.join(calls, "no-meta-dir"), exist_ok=True)


def fx_status_markers(root, calls):
    os.makedirs(calls, exist_ok=True)
    live = helpers.make_call(calls, "2026-08-14_1000-live")
    _write(os.path.join(live, ".transcribing"), f"{os.getpid()}\n")
    dead = helpers.make_call(calls, "2026-08-14_1100-dead")
    _write(os.path.join(dead, ".transcribing"), "999999\n")
    garbage = helpers.make_call(calls, "2026-08-14_1200-garbage")
    _write(os.path.join(garbage, ".transcribing"), "not-a-pid\n")
    helpers.make_call(calls, "2026-08-14_1300-quiet")


def fx_stale_pid(root, calls):
    fx_status_markers(root, calls)
    _write(os.path.join(root, "state", "callrec.pid"), "999999\n")
    _write(os.path.join(root, "state", "callrec.current"),
           os.path.join(calls, "2026-08-14_1300-quiet") + "\n")


def fx_gist(root, calls):
    d = helpers.make_call(calls, "2026-08-14_1000-gist")
    _write(os.path.join(d, "transcript.txt"), gist_transcript())
    _write(os.path.join(calls, "settings.json"), '{"summary_language": "he"}\n')


def fx_gist_plain(root, calls):
    d = helpers.make_call(calls, "2026-08-14_1000-gist")
    _write(os.path.join(d, "transcript.txt"), "[00:00:00] Me: we agreed to ship on Friday\n")


def fx_call_only(root, calls):
    helpers.make_call(calls, "2026-08-14_1000-gist")


def fx_analyze(root, calls):
    d = helpers.make_call(calls, "2026-08-14_1500-analysis", languages={"me": "en"})
    _write(os.path.join(d, "transcript.txt"), LONG_TRANSCRIPT)
    _copy_fake(root, "render-pdf.py")


def fx_analyze_existing(root, calls):
    fx_analyze(root, calls)
    _write(os.path.join(calls, "2026-08-14_1500-analysis", "analysis.md"), "# old analysis\n")


def fx_analyze_fails(root, calls):
    fx_analyze(root, calls)
    _copy_fake(root, "analyze-call.py")


def _copy_fake(root, name):
    os.makedirs(os.path.join(root, "fakes"), exist_ok=True)
    shutil.copy(os.path.join(helpers.FAKES, "fake_log_call.py"), os.path.join(root, "fakes", name))


def fx_transcribe(root, calls):
    d = helpers.make_call(calls, "2026-08-14_1000-two-track")
    helpers.ffmpeg_lavfi(os.path.join(d, "me.m4a"), "sine=frequency=440:sample_rate=16000",
                         16000, 1, seconds=2)
    helpers.ffmpeg_lavfi(os.path.join(d, "them.m4a"), "sine=frequency=880:sample_rate=16000",
                         16000, 1, seconds=2)
    _write(os.path.join(root, "models", "model.bin"), b"model")
    _write(os.path.join(root, "models", "vad.bin"), b"vad")


def fx_transcribe_empty(root, calls):
    d = helpers.make_call(calls, "2026-08-14_1300-empty")
    _write(os.path.join(d, "me.m4a"), b"")
    _write(os.path.join(root, "models", "model.bin"), b"model")
    _write(os.path.join(root, "models", "vad.bin"), b"vad")


# --------------------------------------------------------------------------- cases

C = "<CALLS>"         # replaced by the case's CALLREC_DIR when the command runs
R = "<RT>"            # replaced by the case root


def case(name, argv, fixture=fx_none, env=None, tools=(), files=(), b64=(), tree=False,
         needs_ffmpeg=False):
    return {"name": name, "argv": argv, "fixture": fixture, "env": env or {}, "tools": tools,
            "files": files, "b64": b64, "tree": tree, "needs_ffmpeg": needs_ffmpeg}


GIST_ENV = {"FAKE_OLLAMA_STDIN": R + "/ollama-stdin.bin", "FAKE_OLLAMA_LOG": R + "/ollama.log"}
ANALYZE_ENV = {"CALLREC_NO_ANALYZE": "", "FAKE_CLAUDE_LOG": R + "/claude.log",
               "CALLREC_RENDER_PDF": R + "/fakes/render-pdf.py", "FAKE_CALL_LOG": R + "/calls.log"}
ADIR = C + "/2026-08-14_1500-analysis"
GDIR = C + "/2026-08-14_1000-gist"
TDIR = C + "/2026-08-14_1000-two-track"
TENV = {"CALLREC_MODEL": R + "/models/model.bin", "CALLREC_VAD_MODEL": R + "/models/vad.bin",
        "CALLREC_NO_GIST": "1"}

CASES = [
    case("usage_none", []),
    case("usage_bogus", ["bogus-command"]),
    case("index_tree", ["index"], fx_index_tree, files=["Calls/INDEX.md"]),
    case("index_empty", ["index"], files=["Calls/INDEX.md"]),
    case("prune_dry_audio", ["prune", "--older-than", "90d", "--audio-only", "--dry-run"],
         fx_prune, tree=True),
    case("prune_audio_eq", ["prune", "--older-than=7d", "--audio-only"], fx_prune, tree=True,
         files=["Calls/INDEX.md"]),
    case("prune_full_default", ["prune"], fx_prune, tree=True, files=["Calls/INDEX.md"]),
    case("prune_env_dry", ["prune"], fx_prune, env={"DRY": "1"}, tree=True),
    case("prune_env_dry_other", ["prune", "--older-than", "x7y"], fx_prune,
         env={"DRY": "yes"}, tree=True),
    case("prune_bad_flag", ["prune", "--bogus"], fx_prune, tree=True),
    case("prune_nonnumeric", ["prune", "--older-than", "abc"], fx_prune, tree=True),
    case("prune_missing_value", ["prune", "--older-than"], fx_prune, tree=True),
    case("settings_show", ["settings"]),
    case("settings_set_native", ["settings", "summary-language", "עברית"],
         files=["Calls/settings.json"]),
    case("settings_set_call_auto", ["settings", "call-language", "auto"],
         files=["Calls/settings.json"]),
    case("settings_bad_language", ["settings", "summary-language", "Klingon"]),
    case("settings_missing_value", ["settings", "interface-language"]),
    case("settings_bad_key", ["settings", "bogus"]),
    case("settings_show_env", ["settings"], env={"CALLREC_ANALYSIS_LANG": "French"}),
    case("status_idle", ["status"]),
    case("status_markers", ["status"], fx_status_markers, tree=True),
    case("status_stale", ["status"], fx_stale_pid, tree=True),
    case("fix_audio_clears", ["fix-audio"], fx_stale_pid, tree=True),
    case("stop_not_recording", ["stop"]),
    case("gist_hebrew_bytes", ["gist", GDIR], fx_gist, env=GIST_ENV, tools=("ollama",),
         files=[GDIR.replace(C, "Calls") + "/meta.json", "Calls/INDEX.md", "ollama.log"],
         b64=["ollama-stdin.bin"]),
    case("gist_numeric_coerced", ["gist", GDIR], fx_gist_plain,
         env=dict(GIST_ENV, FAKE_OLLAMA_OUT="42\n"), tools=("ollama",),
         files=[GDIR.replace(C, "Calls") + "/meta.json"]),
    case("gist_empty_output", ["gist", GDIR], fx_gist_plain,
         env=dict(GIST_ENV, FAKE_OLLAMA_OUT="Thinking...\n"), tools=("ollama",),
         files=[GDIR.replace(C, "Calls") + "/meta.json"]),
    case("gist_timeout", ["gist", GDIR], fx_gist_plain,
         env=dict(GIST_ENV, FAKE_OLLAMA_SLEEP="6", CALLREC_GIST_TIMEOUT="1"),
         tools=("ollama",), files=[GDIR.replace(C, "Calls") + "/meta.json"]),
    case("gist_model_env", ["gist", GDIR], fx_gist_plain,
         env=dict(GIST_ENV, CALLREC_GIST_MODEL="tiny:1b"), tools=("ollama",),
         files=["ollama.log"]),
    case("gist_no_transcript", ["gist", GDIR], fx_call_only, tools=("ollama",)),
    case("gist_no_ollama", ["gist", GDIR], fx_gist_plain),
    case("gist_usage", ["gist"]),
    case("analyze_ok", ["analyze", ADIR], fx_analyze, env=ANALYZE_ENV, tools=("claude",),
         files=[ADIR.replace(C, "Calls") + "/analysis.md", ADIR.replace(C, "Calls") + "/meta.json",
                "Calls/INDEX.md", "claude.log", "calls.log"]),
    case("analyse_spelling_timeout", ["analyse", ADIR, "--force", "--include-personal"],
         fx_analyze_fails,
         env=dict(ANALYZE_ENV, CALLREC_ANALYZE=R + "/fakes/analyze-call.py",
                  CALLREC_ANALYZE_TIMEOUT="77", CALLREC_NO_PDF="1"),
         tools=("claude",), files=["calls.log", "Calls/INDEX.md"]),
    case("analyze_exists", ["analyze", ADIR], fx_analyze_existing, env=ANALYZE_ENV,
         tools=("claude",), files=[ADIR.replace(C, "Calls") + "/analysis.md", "calls.log"]),
    case("analyze_force_passthrough", ["analyze", ADIR, "--force"], fx_analyze_existing,
         env=ANALYZE_ENV, tools=("claude",),
         files=[ADIR.replace(C, "Calls") + "/analysis.md", "calls.log"]),
    case("analyze_personal", ["analyze", ADIR], fx_analyze,
         env=dict(ANALYZE_ENV, FAKE_CLAUDE_CLASS="PERSONAL"), tools=("claude",),
         files=[ADIR.replace(C, "Calls") + "/meta.json", "calls.log"]),
    case("analyze_module_fails", ["analyze", ADIR], fx_analyze_fails,
         env=dict(ANALYZE_ENV, CALLREC_ANALYZE=R + "/fakes/analyze-call.py",
                  FAKE_RC_ANALYZE_CALL="3"), tools=("claude",), files=["calls.log"], tree=True),
    case("analyze_no_claude", ["analyze", ADIR], fx_analyze, env=ANALYZE_ENV, tree=True),
    case("analyze_usage", ["analyze"]),
    case("analyze_not_dir", ["analyze", C + "/nope"], tools=("claude",)),
    case("pdf_no_analysis", ["pdf", ADIR], fx_analyze),
    case("pdf_not_dir", ["pdf", C + "/nope"]),
    case("pdf_usage", ["pdf"]),
    case("transcribe_usage", ["transcribe"]),
    case("transcribe_not_dir", ["transcribe", C + "/nope"], tools=("whisper-cli",)),
    case("transcribe_two_tracks", ["transcribe", TDIR], fx_transcribe, env=TENV,
         tools=("whisper-cli",), needs_ffmpeg=True, tree=True,
         files=[TDIR.replace(C, "Calls") + "/transcript.txt",
                TDIR.replace(C, "Calls") + "/meta.json", "Calls/INDEX.md"]),
    case("transcribe_only_empty_track", ["transcribe", C + "/2026-08-14_1300-empty"],
         fx_transcribe_empty, env=TENV, tools=("whisper-cli",), tree=True),
    case("transcribe_missing_model", ["transcribe", TDIR], fx_transcribe,
         env=dict(TENV, CALLREC_MODEL=R + "/models/missing.bin"), tools=("whisper-cli",),
         needs_ffmpeg=True),
    case("transcribe_whisper_fails", ["transcribe", TDIR], fx_transcribe,
         env=dict(TENV, FAKE_WHISPER_FAIL="1"), tools=("whisper-cli",), needs_ffmpeg=True,
         tree=True),
]

# Labels for the slug golden: ASCII, separators, bash echo's own options, non-ASCII capitals
# that towlower maps onto ASCII, scripts with no ASCII at all.
SLUG_INPUTS = ["Acme Diligence", "  --x--  ", "-n", "-neE", "-e", "-n x", "a\\b",
               "Q3 Budget/Review!", "x y  z", "tab\there", "a_b.c-d", "שלום", "Ça va",
               "Kelvin", "İstanbul", "ÀÉ", "ΑΒΓ", "Ａ", "2024", "", "--",
               "UPPER lower 123", "dot.dot..", "émoji 🎉 call"]


# --------------------------------------------------------------------------- running

def subst(value, root, calls):
    return value.replace(C, calls).replace(R, root)


def run_case(c, root, use_bash):
    """Build the fixture under root, run the case, return the raw result (not normalised)."""
    calls = os.path.join(root, "Calls")
    c["fixture"](root, calls)
    env = helpers.base_env(root, tools=c["tools"], on_path=use_bash or None)
    for k, v in c["env"].items():
        env[k] = subst(v, root, calls)
    argv = [subst(a, root, calls) for a in c["argv"]]
    rc, out, err = helpers.run_cli(argv, env, use_bash=use_bash, timeout=120)
    res = {"rc": rc, "stdout": out, "stderr": err, "files": {}}
    for rel in list(c["files"]) + list(c["b64"]):
        p = os.path.join(root, *rel.split("/"))
        if not os.path.exists(p):
            res["files"][rel] = None
            continue
        with open(p, "rb") as f:
            data = f.read()
        res["files"][rel] = (base64.b64encode(data).decode() if rel in c["b64"]
                             else data.decode("utf-8", "replace"))
    if c["tree"]:
        listing = []
        for base, dirs, names in os.walk(root):
            dirs.sort()
            rel = os.path.relpath(base, root).replace(os.sep, "/")
            if rel.split("/")[0] in ("home", "bin", "fakes", "models"):
                continue
            for n in sorted(names):
                listing.append(f"{rel}/{n}" if rel != "." else n)
        res["tree"] = [x for x in listing if not x.startswith("state/callrec.recorder")]
    return res


# --------------------------------------------------------------------------- normalising

BASH_NOISE = [
    # ${2:?usage: ...} prints "<script>: line N: 2: usage: ..."
    (re.compile(r"(?m)^.*callrec: line \d+: 2: "), ""),
    # `--older-than` with no value under set -u
    (re.compile(r"(?m)^.*callrec: line \d+: \$2: unbound variable$"),
     "callrec: --older-than needs a value"),
    # bash's job-control report when the gist watchdog kills ollama ("line N: 123 Done ...",
    # "    124 Terminated: 15 | ollama run ...")
    (re.compile(r"(?m)^.*callrec: line \d+: +\d+ (Done|Terminated|Killed).*\n"
                r"( +\d+ (Done|Terminated|Killed).*\n)*"), ""),
    # int('') in prune's python heredoc: the traceback header lines
    (re.compile(r"(?m)^Traceback \(most recent call last\):\n(  File .*\n(    .*\n)?)+"), ""),
]


def normalise(text, root):
    if text is None:
        return None
    text = text.replace("\r\n", "\n")
    forms = {root, os.path.realpath(root)}
    forms |= {f.replace("\\", "\\\\") for f in forms}     # as escaped inside JSON
    for form in sorted(forms, key=len, reverse=True):
        text = text.replace(form, "<ROOT>")
    # path separators after the root, so Windows paths compare with POSIX ones
    text = re.sub(r"<ROOT>[^\s\"'`)]*", lambda m: m.group(0).replace("\\\\", "/")
                  .replace("\\", "/"), text)
    text = re.sub(r"\(pid \d+\)", "(pid PID)", text)
    for pat, rep in BASH_NOISE:
        text = pat.sub(rep, text)
    return text


def normalise_result(res, root):
    out = {"rc": res["rc"], "stdout": normalise(res["stdout"], root),
           "stderr": normalise(res["stderr"], root),
           "files": {k: normalise(v, root) for k, v in res["files"].items()}}
    if "tree" in res:
        out["tree"] = res["tree"]
    return out


# Documented Windows deviations (PLAN.md section 6, PARITY.md), applied to the expected side
# only when the Windows CLI runs on Windows.
NT_DEVIATIONS = [
    ("recover after a crash (restores output device)",
     "recover after a crash (clears stale state, checks devices)"),
    ("brew install ffmpeg", "re-run install.ps1"),
    ("brew install whisper-cpp", "re-run install.ps1"),
    ("re-run install.sh", "re-run install.ps1"),
]


def nt_expected(expected):
    """What the golden result looks like when produced on Windows."""
    exp = dict(expected)
    for key in ("stdout", "stderr"):
        t = exp.get(key)
        if t is None:
            continue
        for a, b in NT_DEVIATIONS:
            t = t.replace(a, b)
        exp[key] = t
    return exp


def nt_actual(actual):
    """Windows `status` always reports the output device (the Mac prints it only when setout
    is installed, which the hermetic test PATH never has): drop that line, and the
    missing-loopback hint under it (a runner without sound devices has no loopback)."""
    act = dict(actual)
    act["stdout"] = re.sub(r"(?m)^output device → .*\n(?:  ⚠ no loopback device .*\n)?", "",
                           act["stdout"] or "")
    act["stdout"] = re.sub(r"state cleared\. output device → .*",
                           "state cleared. output device → ?", act["stdout"])
    return act


def golden_path(name):
    return os.path.join(helpers.GOLDEN, name + ".json")


def ffmpeg_ok():
    return helpers.real_tool("ffmpeg") is not None


def slug_bash(labels):
    """bin/callrec's slug(), extracted from the script text and run by bash. Never `start`."""
    with open(helpers.BASH_CLI, encoding="utf-8") as f:
        src = f.read()
    m = re.search(r"(?m)^slug\(\) \{.*\}$", src)
    if not m:
        raise RuntimeError("slug() not found in bin/callrec")
    script = m.group(0) + '\nfor a in "$@"; do slug "$a"; printf "\\0"; done\n'
    env = {"PATH": "/usr/bin:/bin", "LC_ALL": "en_US.UTF-8", "LANG": "en_US.UTF-8"}
    p = subprocess.run(["bash", "-c", script, "slug"] + labels, env=env,
                       capture_output=True, check=True)
    outs = p.stdout.decode("utf-8").split("\0")[:-1]
    return [o.rstrip("\n") for o in outs]
