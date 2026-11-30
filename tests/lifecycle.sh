#!/bin/bash
# Lifecycle tests: start/stop against the REAL microphone.
#
# e2e.sh covers everything downstream of capture by synthesising audio. This covers the
# part it cannot: actually starting ffmpeg on a device, the disk-safety cap firing, and
# what happens when the recorder dies mid-call. Uses room mode (mic only) so it does not
# need BlackHole and never touches your output device.
#
# Requires microphone permission for the terminal running it.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CALLREC="$HERE/../bin/callrec"
WORK="$(mktemp -d /tmp/callrec-life.XXXXXX)"
export CALLREC_DIR="$WORK/Calls"
export CALLREC_STATE="$WORK/state"
export CALLREC_NO_GIST=1   # keep these tests about the recorder, not the summariser
export CALLREC_NO_ANALYZE=1  # no test may send a transcript to Claude
mkdir -p "$CALLREC_DIR" "$CALLREC_STATE"
trap 'pkill -f "callrec-life" 2>/dev/null; rm -rf "$WORK"' EXIT

PASS=0; FAIL=0; SKIP=0
ok()  { PASS=$((PASS+1)); printf '  \033[32m✓\033[0m %s\n' "$1"; }
bad() { FAIL=$((FAIL+1)); printf '  \033[31m✗ %s\033[0m\n' "$1"; }
skip() { SKIP=$((SKIP+1)); printf '  \033[33m~ skipped: %s\033[0m\n' "$1"; }
t()   { printf '\n\033[1m▸ %s\033[0m\n' "$1"; }
assert_contains() { case "$1" in *"$2"*) ok "$3" ;; *) bad "$3 — expected '$2' in: $1" ;; esac; }
assert_eq() { [ "$1" = "$2" ] && ok "$3" || bad "$3 — expected '$2', got '$1'"; }
assert_file() { [ -f "$1" ] && ok "$2" || bad "$2 — missing file $1"; }

# ponytail: everything below runs against real hardware, where nothing takes the same
# length of time twice. A check written as "run the command once, assert on what it said"
# is a coin flip whenever the thing it looks for is transient — and it fails on a machine
# that is merely busy, which reads as a bug in callrec rather than a bug in the test.
#
# assert_within <budget-secs> <actual-secs> <label>
#   A duration check whose budget says "well under X", not "about X". Every timing bound
#   in this file is a generous upper bound chosen to separate two *orders of magnitude*
#   (returning immediately vs. blocking on whisper for minutes), never to measure
#   performance. Tightening one to look precise is how it starts failing on a loaded
#   laptop — and a red test that means "your machine was busy" trains you to ignore it.
#
# For a state that is *arriving* (a transcript being written), use a bounded poll loop at
# the call site — `for _ in $(seq 1 120); do [ -f "$f" ] && break; sleep 1; done`. For a
# state that is *transient* (a job that is currently running), do not assert on catching
# it at all; assert on either it being caught or its outcome having landed. See the detach
# test below for why.
assert_within() {
  /usr/bin/python3 -c "import sys; sys.exit(0 if $2 < $1 else 1)" \
    && ok "$3 (${2}s, budget ${1}s)" || bad "$3 — took ${2}s, budget was ${1}s"
}

# make_call <dirname> <mode> — a call folder with valid meta but no audio
make_call() {
  local d="$CALLREC_DIR/$1" mode="$2"
  mkdir -p "$d"
  local tracks='{"me":"me.m4a","them":"them.m4a"}'
  [ "$mode" = room ] && tracks='{"room":"room.m4a"}'
  /usr/bin/python3 -c "
import json, sys, time
json.dump({'label': sys.argv[1], 'mode': sys.argv[2], 'tracks': json.loads(sys.argv[3]),
           'started_at': '2026-08-14T16:00:00+01:00', 'started_epoch': int(time.time()) - 600,
           'duration_seconds': 600, 'callrec_version': 2, 'gist': ''},
          open(sys.argv[4], 'w'), indent=2)" "$1" "$mode" "$tracks" "$d/meta.json"
  echo "$d"
}

# ponytail: redirect start's output to a file, never a pipe. ffmpeg inherits the fd and
# keeps it open for the whole recording, so a pipe makes the caller appear to hang.
start() { "$CALLREC" start "$@" > "$WORK/start.log" 2>&1; }

# ---------------------------------------------------------------------------
t "disk safety: CALLREC_MAX_SECONDS stops the recorder on its own"
CALLREC_MAX_SECONDS=3 start -r captest
assert_contains "$(cat "$WORK/start.log")" "recording (room)" "recording started"
PID="$(cat "$CALLREC_STATE/callrec.pid" 2>/dev/null)"
[ -n "$PID" ] && ok "pidfile written" || bad "no pidfile"
# wait up to 20s for ffmpeg to hit its own -t limit and exit
for _ in $(seq 1 40); do kill -0 "$PID" 2>/dev/null || break; sleep 0.5; done
if kill -0 "$PID" 2>/dev/null; then
  bad "ffmpeg still running after 20s — the -t cap did not fire"
  kill -9 "$PID" 2>/dev/null
else
  ok "ffmpeg exited by itself at the cap (a forgotten recording cannot fill the disk)"
fi
D="$(cat "$CALLREC_STATE/callrec.current")"
DUR="$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$D/room.m4a" 2>/dev/null)"
DUR_INT="${DUR%%.*}"
[ "${DUR_INT:-99}" -le 5 ] && ok "audio truncated to the cap (${DUR}s, asked for 3s)" \
  || bad "expected ~3s of audio, got ${DUR}s"

# ---------------------------------------------------------------------------
t "recovery: a killed recorder is detected and cleaned up"
"$CALLREC" fix-audio >/dev/null 2>&1
start -r crashtest
PID="$(cat "$CALLREC_STATE/callrec.pid")"
sleep 2
kill -9 "$PID" 2>/dev/null
sleep 1
assert_contains "$("$CALLREC" status 2>&1)" "STALE" "status reports a dead recorder"
"$CALLREC" fix-audio >/dev/null 2>&1
[ ! -f "$CALLREC_STATE/callrec.pid" ] && ok "fix-audio cleared the stale pidfile" \
  || bad "pidfile survived fix-audio"
assert_contains "$("$CALLREC" status 2>&1)" "idle" "back to idle"

# ---------------------------------------------------------------------------
t "recovery: start refuses to double-record, but not because of a stale pidfile"
start -r doubletest
PID="$(cat "$CALLREC_STATE/callrec.pid")"
OUT2="$("$CALLREC" start -r doubletest2 2>&1)"
assert_contains "$OUT2" "already recording" "a second start is refused while one is live"
kill -9 "$PID" 2>/dev/null; sleep 1
# the pidfile is now stale — start must proceed rather than refuse forever
start -r afterstale
assert_contains "$(cat "$WORK/start.log")" "recording (room)" "start works again after a crash (stale pidfile ignored)"
"$CALLREC" stop >/dev/null 2>&1
assert_eq "$?" "0" "stop after the recovered start succeeds"

# ---------------------------------------------------------------------------
t "mis-click: start then immediately stop leaves nothing behind"
start -r misclick
OUT="$("$CALLREC" stop 2>&1)"
assert_eq "$?" "0" "an empty recording is not an error"
assert_contains "$OUT" "no audio recorded" "says plainly that nothing was captured"
[ -z "$(ls -d "$CALLREC_DIR"/*misclick 2>/dev/null)" ] && ok "empty call folder cleaned up" \
  || bad "an empty folder was left in ~/Calls"
assert_contains "$("$CALLREC" status 2>&1)" "idle" "state is clean afterwards"

t "mis-click cleanup never deletes anything it did not create"
start -r precious
PID="$(cat "$CALLREC_STATE/callrec.pid")"
sleep 1
kill -INT "$PID" 2>/dev/null; sleep 1
PD="$(cat "$CALLREC_STATE/callrec.current")"
: > "$PD/room.m4a"                       # simulate a useless track
echo "hand written note" > "$PD/notes.md"  # ...next to something the user owns
OUT="$("$CALLREC" stop 2>&1)"
[ -f "$PD/notes.md" ] && ok "a folder with unexpected files is left alone" \
  || bad "DELETED a folder containing a user file"
assert_contains "$OUT" "leaving it alone" "says why it did not clean up"

# ---------------------------------------------------------------------------
t "detach: stop returns immediately and transcribes in the background"
# ponytail: stop used to block for the whole of whisper, freezing the menu bar app and
# stopping you starting the next call. It must now hand back in well under a second.
start -r detach
sleep 3
say -v Albert "Detaching the transcription so the interface stays responsive." 2>/dev/null
T0=$(/usr/bin/python3 -c 'import time;print(time.time())')
STOPOUT="$("$CALLREC" stop 2>&1)"
T1=$(/usr/bin/python3 -c 'import time;print(time.time())')
ELAPSED=$(/usr/bin/python3 -c "print('%.2f' % ($T1-$T0))")
# A transcription takes minutes; stop should take milliseconds. The budget only has to
# separate those two, so give it room — a loaded machine must not read as a regression.
assert_within 5 "$ELAPSED" "stop returned immediately instead of blocking on whisper"
assert_contains "$STOPOUT" "transcribing in the background" "says where the transcript will appear"
DD="$(ls -d "$CALLREC_DIR"/*detach 2>/dev/null | head -1)"

# ponytail: this used to assert `status` says "transcribing →" the instant stop returned,
# which is a race the test loses roughly whenever the machine is quick. Measured: the
# detached child lives about 1.0s for a 3s recording, and the four python calls above burn
# ~0.25s of that before we get here — so the window is real but only ~0.8s wide, and a warm
# page cache closes it entirely.
#
# The property actually under test is "stop handed the work off and returned" — and that is
# just as true if the child has already finished as if it is still going. So accept either
# proof. The non-blocking half is pinned independently by assert_within above, so nothing
# is lost by not insisting on catching the marker mid-flight.
S="$("$CALLREC" status 2>&1)"
if case "$S" in *"transcribing →"*) true ;; *) false ;; esac; then
  ok "status reports the background job while it runs"
elif [ -f "$DD/transcript.txt" ]; then
  ok "background job already finished (too fast to catch mid-flight — still detached)"
else
  bad "status showed no running job and no transcript appeared: $S"
fi
# now wait for it and confirm the work really happened
for _ in $(seq 1 120); do [ -f "$DD/transcript.txt" ] && [ ! -f "$DD/.transcribing" ] && break; sleep 1; done
[ ! -f "$DD/.transcribing" ] && ok "marker cleaned up when the job finished" \
  || bad "marker left behind — status would report a phantom job forever"
assert_file "$DD/transcript.txt" "transcript produced by the detached job"
assert_contains "$("$CALLREC" status 2>&1)" "idle" "status is clean afterwards"

t "detach: a transcription killed by a reboot is reported, not counted forever"
DEAD="$(make_call 2026-08-14_1600-stalled call)"
echo 999999 > "$DEAD/.transcribing"          # a pid that cannot exist
S="$("$CALLREC" status 2>&1)"
assert_contains "$S" "stalled transcription" "a dead job is called out"
assert_contains "$S" "callrec transcribe" "and tells you how to retry it"
[ ! -f "$DEAD/.transcribing" ] && ok "stale marker swept" || bad "stale marker survived"

# ---------------------------------------------------------------------------
t "app contract: start's output must go to a file, never a pipe"
# ponytail: `callrec start` backgrounds ffmpeg, which inherits the caller's stdout and holds
# it for the WHOLE recording. Read that through a pipe and the read never returns — which is
# exactly how the menu bar app came to beachball forever on "Start recording" while ffmpeg
# recorded away with no way to stop it. These two assertions pin both halves of that.
T0=$(/usr/bin/python3 -c 'import time;print(time.time())')
bash -c "'$CALLREC' start -r filetest > '$WORK/f.log' 2>&1"
T1=$(/usr/bin/python3 -c 'import time;print(time.time())')
FEL=$(/usr/bin/python3 -c "print('%.2f' % ($T1-$T0))")
# The pipe version below blocks for the WHOLE recording (capped at 4h). Anything that
# returns at all proves the file redirect works; 20s is deliberately loose, because
# `start` probes the audio devices with ffmpeg and that is slow on a busy machine.
assert_within 20 "$FEL" "with a file redirect, start returns instead of hanging on ffmpeg's fd"
assert_contains "$(cat "$WORK/f.log")" "recording (room)" "and the recording really started"

# now show the pipe version genuinely blocks, so this guard is not theatre
( "$CALLREC" status > /dev/null 2>&1; cat "$CALLREC_STATE/callrec.pid" >/dev/null 2>&1 ) || true
( "$CALLREC" stop >/dev/null 2>&1 )
sleep 1
( "$CALLREC" start -r pipehazard | cat > /dev/null ) &
READER=$!
disown "$READER" 2>/dev/null || true   # keep bash from printing "Killed: 9" when we reap it
sleep 5
if kill -0 "$READER" 2>/dev/null; then
  ok "a pipe reader is STILL blocked after 5s — ffmpeg holds the write end open"
else
  bad "pipe reader exited early; the hazard sh() guards against may have changed"
fi
kill -9 "$READER" 2>/dev/null
wait "$READER" 2>/dev/null || true
"$CALLREC" stop >/dev/null 2>&1
sleep 1
assert_contains "$("$CALLREC" status 2>&1)" "idle" "cleaned up after the pipe experiment"

# ---------------------------------------------------------------------------
t "menu bar contract: the app can recover state it did not start"
# ponytail: CallRecBar used to keep its state purely in memory, so relaunching the app (or
# starting from the terminal) left the menu bar saying "idle" while ffmpeg ran — and the
# click meant to STOP was sent as a START, refused, and looked like a dead button. The app
# now greps `callrec status` for "recording →" and reads meta.json for the mode and elapsed
# time. These assert that contract so changing the wording cannot silently break the UI.
start -r contract
S="$("$CALLREC" status 2>&1)"
assert_contains "$S" "recording →" "status emits the marker the app greps for"
CD="$(cat "$CALLREC_STATE/callrec.current" 2>/dev/null)"
[ -n "$CD" ] && [ -d "$CD" ] && ok "callrec.current names the live call directory" \
  || bad "callrec.current missing or not a directory"
MODE="$(/usr/bin/python3 -c 'import json,sys;print(json.load(open(sys.argv[1]+"/meta.json")).get("mode"))' "$CD" 2>/dev/null)"
assert_eq "$MODE" "room" "meta.json exposes the mode (drives the mic-vs-stop icon)"
EL="$(/usr/bin/python3 -c 'import json,time,sys;print(int(time.time())-json.load(open(sys.argv[1]+"/meta.json"))["started_epoch"])' "$CD" 2>/dev/null)"
[ "${EL:-99999}" -ge 0 ] && [ "${EL:-99999}" -lt 120 ] && ok "elapsed recoverable from meta (${EL}s) for a true timer" \
  || bad "could not recover elapsed time from meta.json"
"$CALLREC" stop >/dev/null 2>&1
assert_contains "$("$CALLREC" status 2>&1)" "idle" "status reports idle once stopped"

# ---------------------------------------------------------------------------
t "setvol: volume is controllable even while output is an aggregate"
if command -v setvol >/dev/null; then
  SPK="$(setout 2>/dev/null)"
  BASE="$(setvol "$SPK" 2>/dev/null)"
  if [ -n "$BASE" ]; then
    ok "read speaker volume ($BASE)"
    DOWN="$(setvol "$SPK" -0.1 2>/dev/null)"
    /usr/bin/python3 -c "import sys; sys.exit(0 if float('$DOWN') < float('$BASE') else 1)" 2>/dev/null \
      && ok "volume can be lowered ($BASE → $DOWN)" || bad "volume did not change"
    setvol "$SPK" "$BASE" >/dev/null 2>&1
    assert_eq "$(setvol "$SPK" 2>/dev/null)" "$BASE" "volume restored to where it started"
  else
    skip "'$SPK' exposes no volume control"
  fi
else
  skip "setvol not on PATH"
fi

# ---------------------------------------------------------------------------
t "two-track capture: one ffmpeg, two aligned outputs, on real devices"
# ponytail: the call-mode capture command cannot be exercised without BlackHole, but its
# risky part is the shape — two avfoundation inputs and two outputs from ONE process, so a
# single SIGINT stops both and the tracks share a clock. Prove that against real hardware by
# opening the microphone twice. When BlackHole lands, the only new variable is the device.
TT="$WORK/twotrack"; mkdir -p "$TT"
MIC_IDX="$(ffmpeg -f avfoundation -list_devices true -i "" 2>&1 \
  | awk '/audio devices/{a=1;next} /^\[.*\] \[/{if(a)print}' \
  | grep -i microphone | head -1 | sed -E 's/.*\[([0-9]+)\].*/\1/')"
if [ -n "$MIC_IDX" ]; then
  ffmpeg -nostdin -loglevel error \
    -f avfoundation -i ":$MIC_IDX" \
    -f avfoundation -i ":$MIC_IDX" \
    -map 0:a -c:a aac -b:a 64k -ac 1 -t 3 "$TT/a.m4a" \
    -map 1:a -c:a aac -b:a 64k -ac 1 -t 3 "$TT/b.m4a" &
  FF=$!
  for _ in $(seq 1 40); do kill -0 "$FF" 2>/dev/null || break; sleep 0.5; done
  kill -0 "$FF" 2>/dev/null && { bad "two-output ffmpeg did not exit at its cap"; kill -9 "$FF"; } \
    || ok "one process wrote both tracks and exited at the cap"
  DA="$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$TT/a.m4a" 2>/dev/null)"
  DB="$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$TT/b.m4a" 2>/dev/null)"
  [ -s "$TT/a.m4a" ] && [ -s "$TT/b.m4a" ] && ok "both tracks written (${DA}s / ${DB}s)" \
    || bad "a two-output capture produced a missing or empty track"
  SKEW="$(/usr/bin/python3 -c "print(round(abs(float('${DA:-0}')-float('${DB:-9}')),3))" 2>/dev/null)"
  # ponytail: 0.5s, not the 0.2s this used to demand. What the merge actually needs is that
  # the tracks share a clock — merge-tracks.py pairs segments inside a 4000ms window, so
  # half a second is still an order of magnitude inside tolerance. The old bound was tight
  # enough to trip on two avfoundation opens of one device under load, which would have
  # looked like clock drift when it was really just a busy machine.
  /usr/bin/python3 -c "import sys; sys.exit(0 if ${SKEW:-9} <= 0.5 else 1)" 2>/dev/null \
    && ok "tracks are clock-aligned (${SKEW}s apart — the merge depends on this)" \
    || bad "tracks drifted ${SKEW}s apart; timestamp merging would be unreliable"
else
  bad "no microphone index found"
fi

# ---------------------------------------------------------------------------
t "full round trip: start → stop → transcript → index"
start -r roundtrip
sleep 1
say -v Albert "Recording a short round trip test for the lifecycle suite." 2>/dev/null
sleep 1
STOPOUT="$("$CALLREC" stop 2>&1)"
assert_contains "$STOPOUT" "saved →" "stop finalised the recording"
assert_contains "$STOPOUT" "transcribing in the background" "transcription was detached"
RT="$(ls -d "$CALLREC_DIR"/*roundtrip 2>/dev/null | head -1)"
# ponytail: stop no longer waits for whisper, so the test must. Everything below is about
# the transcript, which does not exist until the detached job lands.
for _ in $(seq 1 120); do [ -f "$RT/transcript.txt" ] && break; sleep 1; done
assert_file "$RT/transcript.txt" "detached job produced the transcript"
assert_contains "$(cat "$CALLREC_DIR/INDEX.md")" "roundtrip" "call appears in INDEX.md"

# ponytail: whether the mic actually HEARS `say` depends on the room and on the speakers not
# being muted — neither is a property of this code. Measure the recording first and skip the
# content assertions when nothing audible was captured, instead of reporting a red test for
# a muted Mac. Silence-in/empty-out is itself correct behaviour and is asserted either way.
PEAK="$(ffmpeg -i "$RT/room.m4a" -af volumedetect -f null /dev/null 2>&1 \
        | sed -nE 's/.*max_volume: (-?[0-9.]+) dB.*/\1/p' | tail -1)"
AUDIBLE="$(/usr/bin/python3 -c "print(1 if float('${PEAK:--99}') > -35 else 0)" 2>/dev/null || echo 0)"
if [ "$AUDIBLE" = 1 ]; then
  [ -s "$RT/transcript.txt" ] && ok "transcript is non-empty (peak ${PEAK} dB)" \
    || bad "audible speech at ${PEAK} dB produced no transcript"
  assert_contains "$(cat "$RT/transcript.txt" 2>/dev/null)" "Room:" "labelled Room"
else
  printf '  \033[33m~ skipped: nothing audible captured (peak %s dB — speakers muted or room silent)\033[0m\n' "${PEAK:-?}"
  # The valuable assertion in this case: silence must NOT produce invented text.
  [ ! -s "$RT/transcript.txt" ] && ok "silence produced an EMPTY transcript, not a hallucination" \
    || bad "silence produced text: $(cat "$RT/transcript.txt")"
fi
DURJ="$(/usr/bin/python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["duration_seconds"])' "$RT/meta.json" 2>/dev/null)"
[ "${DURJ:-0}" -ge 1 ] && ok "duration recorded (${DURJ}s)" || bad "duration missing"

printf '\n\033[1m%d passed, %d failed, %d skipped\033[0m\n' "$PASS" "$FAIL" "$SKIP"
[ "$FAIL" -eq 0 ]
