#!/bin/bash
# End-to-end tests for callrec.
#
# These drive the REAL pipeline — real audio, real ffmpeg, real whisper.cpp, real model —
# but synthesise the audio with `say` instead of needing a live call. That covers
# everything downstream of the microphone: transcode → transcribe → merge → label →
# index → prune. Live device capture is tests/live.sh (needs mic permission + BlackHole).
#
#   tests/e2e.sh          run everything
#   tests/e2e.sh -k index run only tests whose name contains "index"
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CALLREC="$HERE/../bin/callrec"
FILTER="${2:-}"

WORK="$(mktemp -d /tmp/callrec-e2e.XXXXXX)"
export CALLREC_DIR="$WORK/Calls"
export CALLREC_STATE="$WORK/state"
mkdir -p "$CALLREC_DIR" "$CALLREC_STATE"
# The analysis step sends the transcript to Claude. No test may do that: it costs money and
# breaks the offline guarantee the suite is meant to prove. (It was missing here until
# 2026-11-30, so every e2e run had been calling `claude -p` on the synthetic calls.)
export CALLREC_NO_ANALYZE=1
trap 'rm -rf "$WORK"' EXIT

PASS=0; FAIL=0; SKIP=0
CURRENT=""

t() { # t <name> — start a test
  CURRENT="$1"
  if [ -n "$FILTER" ] && [[ "$1" != *"$FILTER"* ]]; then CURRENT=""; return 1; fi
  printf '\n\033[1m▸ %s\033[0m\n' "$1"
  return 0
}
ok()   { PASS=$((PASS+1)); printf '  \033[32m✓\033[0m %s\n' "$1"; }
bad()  { FAIL=$((FAIL+1)); printf '  \033[31m✗ %s\033[0m\n' "$1"; }
skip() { SKIP=$((SKIP+1)); printf '  \033[33m~ skipped: %s\033[0m\n' "$1"; }

assert_contains() { # <haystack> <needle> <label>
  case "$1" in *"$2"*) ok "$3" ;; *) bad "$3 — expected to find '$2' in:"; echo "$1" | sed 's/^/      /' ;; esac
}
assert_not_contains() {
  case "$1" in *"$2"*) bad "$3 — did not expect '$2'"; echo "$1" | sed 's/^/      /' ;; *) ok "$3" ;; esac
}
assert_eq() { [ "$1" = "$2" ] && ok "$3" || { bad "$3 — expected '$2', got '$1'"; }; }
assert_file() { [ -f "$1" ] && ok "$2" || bad "$2 — missing file $1"; }
assert_no_file() { [ ! -e "$1" ] && ok "$2" || bad "$2 — file should be gone: $1"; }

# speak <outfile.m4a> <delay-ms> <voice> <text>
speak() {
  local out="$1" delay="$2" voice="$3" text="$4"
  local aiff="$WORK/$(basename "$out" .m4a)-$RANDOM.aiff"
  say -v "$voice" -o "$aiff" "$text" 2>/dev/null || { echo "say failed" >&2; return 1; }
  if [ "$delay" -gt 0 ]; then
    ffmpeg -nostdin -loglevel error -y -i "$aiff" -af "adelay=${delay}:all=1" \
      -ar 44100 -ac 1 -c:a aac -b:a 64k "$out"
  else
    ffmpeg -nostdin -loglevel error -y -i "$aiff" -ar 44100 -ac 1 -c:a aac -b:a 64k "$out"
  fi
  rm -f "$aiff"
}

# make_call <dirname> <mode> [started_epoch]
make_call() {
  local d="$CALLREC_DIR/$1" mode="$2" epoch="${3:-$(date +%s)}"
  mkdir -p "$d"
  local tracks='{"me":"me.m4a","them":"them.m4a"}'
  [ "$mode" = room ] && tracks='{"room":"room.m4a"}'
  cat > "$d/meta.json" <<EOF
{
  "label": "$1",
  "mode": "$mode",
  "tracks": $tracks,
  "started_at": "$(date -r "$epoch" -Iseconds)",
  "started_epoch": $epoch,
  "duration_seconds": 1800,
  "callrec_version": 2,
  "gist": ""
}
EOF
  echo "$d"
}

command -v whisper-cli >/dev/null || { echo "whisper-cli missing — brew install whisper-cpp"; exit 1; }
command -v ffmpeg >/dev/null || { echo "ffmpeg missing — brew install ffmpeg"; exit 1; }
MODEL="${CALLREC_MODEL:-$HOME/.cache/whisper/ggml-large-v3-turbo.bin}"
[ -f "$MODEL" ] || { echo "model missing: $MODEL"; exit 1; }

# ---------------------------------------------------------------------------
if t "two-track call: speakers are labelled and ordered"; then
  D="$(make_call 2026-08-14_1000-acme-diligence call)"
  speak "$D/me.m4a"   0    Albert "Hi Sarah, thanks for hopping on the call today."
  speak "$D/them.m4a" 6000 Daniel "No problem at all. Our valuation is forty million dollars."
  OUT="$("$CALLREC" transcribe "$D" 2>&1)"
  assert_file "$D/transcript.txt" "transcript.txt written"
  TXT="$(cat "$D/transcript.txt" 2>/dev/null)"
  echo "$TXT" | sed 's/^/      | /'
  assert_contains "$TXT" "Me:" "mic track labelled Me"
  assert_contains "$TXT" "Them:" "system track labelled Them"
  assert_eq "$(echo "$TXT" | head -1 | grep -o 'Me:\|Them:')" "Me:" "Me speaks first (t=0 before t=6s)"
  assert_contains "$TXT" "[00:00:0" "timestamps present"
  # The far side starts 6s in. This is the assertion the whole two-track design rests on:
  # without VAD, whisper folds the leading silence into segment 1 and reports 00:00:00.
  THEM_TS="$(echo "$TXT" | grep 'Them:' | head -1 | sed -E 's/^\[([0-9:]+)\].*/\1/')"
  THEM_SEC="$(echo "$THEM_TS" | awk -F: '{print $1*3600+$2*60+$3}')"
  [ "${THEM_SEC:-0}" -ge 5 ] && [ "${THEM_SEC:-0}" -le 7 ] \
    && ok "Them timestamp accurate ($THEM_TS ≈ 6s delay)" \
    || bad "Them timestamp should be ~00:00:06, got $THEM_TS — is VAD enabled?"
  assert_file "$D/me.json" "per-track JSON kept (me)"
  assert_file "$D/them.json" "per-track JSON kept (them)"
  assert_no_file "$D/me.wav" "intermediate wav cleaned up"
  assert_contains "$OUT" "transcript →" "reports transcript path"
fi

# ---------------------------------------------------------------------------
if t "room mode: single track labelled Room"; then
  D="$(make_call 2026-08-14_1100-standup room)"
  speak "$D/room.m4a" 0 Albert "Let's start the standup. Dana is on shipping the recorder."
  "$CALLREC" transcribe "$D" >/dev/null 2>&1
  TXT="$(cat "$D/transcript.txt" 2>/dev/null)"
  echo "$TXT" | sed 's/^/      | /'
  assert_contains "$TXT" "Room:" "room track labelled Room"
  assert_not_contains "$TXT" "Me:" "no Me label in room mode"
fi

# ---------------------------------------------------------------------------
if t "auto language: Hebrew and English on the same call"; then
  D="$(make_call 2026-08-14_1200-mixed-lang call)"
  speak "$D/me.m4a"   0    Carmit "שלום, מה שלומך היום"
  speak "$D/them.m4a" 5000 Daniel "I am doing very well, thank you for asking."
  "$CALLREC" transcribe "$D" >/dev/null 2>&1
  LANGS="$(/usr/bin/python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("languages"))' "$D/meta.json")"
  echo "      | languages: $LANGS"
  assert_contains "$LANGS" "'me': 'he'" "Hebrew detected on the mic track"
  assert_contains "$LANGS" "'them': 'en'" "English detected on the system track"
fi

# ---------------------------------------------------------------------------
if t "auto language: Hindi, French, Spanish, Italian, Arabic, Hebrew"; then
  # One room-mode call per language, no language hint anywhere. Each must be detected as
  # itself and come out in its own script, with a key word intact.
  # lang|voice|sentence|word that must survive
  while IFS='|' read -r LANG VOICE SAY WORD; do
    D="$(make_call "2026-08-14_1300-lang-$LANG" room)"
    speak "$D/room.m4a" 0 "$VOICE" "$SAY"
    "$CALLREC" transcribe "$D" >/dev/null 2>&1
    GOT="$(/usr/bin/python3 -c 'import json,sys;print((json.load(open(sys.argv[1], encoding="utf-8")).get("languages") or {}).get("room",""))' "$D/meta.json")"
    TXT="$(cat "$D/transcript.txt" 2>/dev/null)"
    echo "      | $LANG → $GOT: $TXT"
    assert_eq "$GOT" "$LANG" "$LANG detected as $LANG"
    assert_contains "$TXT" "$WORD" "$LANG transcript keeps '$WORD'"
  done <<'LANGS'
hi|Lekha|नमस्ते सबको। मैं अगली तिमाही के बजट के बारे में बात करना चाहती हूँ।|बजट
fr|Thomas|Bonjour à tous. Je voudrais parler du budget du prochain trimestre.|trimestre
es|Mónica|Hola a todos. Quiero hablar del presupuesto del próximo trimestre.|presupuesto
it|Alice|Ciao a tutti. Vorrei parlare del budget del prossimo trimestre.|trimestre
ar|Majed|مرحبا بالجميع. أريد أن أتحدث عن ميزانية الربع القادم.|ميزانية
he|Carmit|שלום לכולם. אני רוצה לדבר על התקציב של הרבעון הבא.|התקציב
LANGS
fi

# ---------------------------------------------------------------------------
if t "auto language: a track detected as Urdu is redone as Hindi"; then
  # whisper hears Hindi as Urdu often enough to matter, and then writes Arabic script.
  # A stand-in whisper-cli reports Urdu on auto-detect, so the redo path runs for real.
  SHIM="$WORK/shim"; mkdir -p "$SHIM"
  cat > "$SHIM/whisper-cli" <<'SH'
#!/bin/bash
lang=auto; of=""
while [ $# -gt 0 ]; do case "$1" in -l) lang="$2"; shift ;; -of) of="$2"; shift ;; esac; shift; done
echo "$lang" >> "$(dirname "$of")/whisper-calls.log"
[ "$lang" = hi ] && [ "${WHISPER_SHIM_FAIL_HI:-0}" = 1 ] && exit 1
[ "$lang" = auto ] && det=ur || det="$lang"
printf '{"result":{"language":"%s"},"transcription":[{"offsets":{"from":0,"to":3000},"text":" नमस्ते सबको"}]}' "$det" > "$of.json"
SH
  chmod +x "$SHIM/whisper-cli"
  D="$(make_call 2026-08-14_1400-urdu room)"
  speak "$D/room.m4a" 0 Lekha "नमस्ते सबको"
  PATH="$SHIM:$PATH" "$CALLREC" transcribe "$D" >/dev/null 2>&1
  GOT="$(/usr/bin/python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("languages"))' "$D/meta.json")"
  assert_contains "$GOT" "'room': 'hi'" "Urdu detection ends up as Hindi"
  assert_eq "$(tr '\n' ' ' < "$D/whisper-calls.log")" "auto hi " "auto-detect first, then forced Hindi"
  D2="$(make_call 2026-08-14_1401-urdu-kept room)"
  speak "$D2/room.m4a" 0 Lekha "नमस्ते सबको"
  CALLREC_URDU_AS_HINDI=0 PATH="$SHIM:$PATH" "$CALLREC" transcribe "$D2" >/dev/null 2>&1
  GOT2="$(/usr/bin/python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("languages"))' "$D2/meta.json")"
  assert_contains "$GOT2" "'room': 'ur'" "CALLREC_URDU_AS_HINDI=0 keeps Urdu"
  # a failed Hindi redo must not cost the transcript the Urdu pass already produced
  D3="$(make_call 2026-08-14_1402-urdu-redo-fails room)"
  speak "$D3/room.m4a" 0 Lekha "नमस्ते सबको"
  WHISPER_SHIM_FAIL_HI=1 PATH="$SHIM:$PATH" "$CALLREC" transcribe "$D3" >/dev/null 2>&1
  GOT3="$(/usr/bin/python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("languages"))' "$D3/meta.json")"
  assert_contains "$GOT3" "'room': 'ur'" "failed Hindi redo keeps the Urdu pass"
  assert_file "$D3/transcript.txt" "transcript still written after a failed redo"
fi

# ---------------------------------------------------------------------------
if t "analyze: finds claude in ~/.local/bin under the menu-bar app's PATH"; then
  # The app runs callrec with a fixed PATH that lacks ~/.local/bin, where the native
  # installer puts claude. A stand-in claude there must still be reached. Nothing is sent.
  FAKEHOME="$WORK/fakehome"; mkdir -p "$FAKEHOME/.local/bin"
  cat > "$FAKEHOME/.local/bin/claude" <<'SH'
#!/bin/bash
cat >/dev/null
case "$2" in
  Classify*) echo WORK ;;
  *) printf '## Primary points\n- stub\n## Action items\nNone.\n## Sentiment\nNeutral.\n' ;;
esac
SH
  chmod +x "$FAKEHOME/.local/bin/claude"
  D="$(make_call 2026-08-14_1500-app-path call)"
  for i in 1 2 3 4 5 6; do echo "[00:00:0$i] Me: line $i of a call that is long enough to be worth analysing"; done > "$D/transcript.txt"
  env -i HOME="$FAKEHOME" USER="$USER" CALLREC_DIR="$CALLREC_DIR" CALLREC_STATE="$CALLREC_STATE" \
    PATH="/opt/homebrew/bin:/usr/local/bin:$(dirname "$CALLREC"):/usr/bin:/bin:/usr/sbin:/sbin" \
    "$CALLREC" analyze "$D" >/dev/null 2>&1
  assert_file "$D/analysis.md" "analysis written with the app's PATH"
  assert_contains "$(cat "$D/analysis.md" 2>/dev/null)" "## Sentiment" "analysis has the common sections"
fi

# ---------------------------------------------------------------------------
if t "pdf: analysis.md becomes a real, multi-script analysis.pdf"; then
  if ! /usr/bin/python3 -c 'import importlib.util as u,sys
s=u.spec_from_file_location("r",sys.argv[1]);m=u.module_from_spec(s);s.loader.exec_module(m)
sys.exit(0 if m.find_browser() else 1)' "$(dirname "$CALLREC")/render-pdf.py"; then
    skip "no Chromium-family browser installed"
  else
    D="$(make_call 2026-08-14_1600-pdf call)"
    printf '## Primary points\n- Budget cut, "הדוח עד יום חמישי" [the report by Thursday]\n- "هذا عادل" [fair]\n\n## Action items\n| Owner | Task | Deadline | Agreed? |\n|---|---|---|---|\n| Me | Send report | Thursday | Yes |\n\n## Sentiment\n- **Overall:** positive\n' > "$D/analysis.md"
    "$CALLREC" pdf "$D" >/dev/null 2>&1
    assert_file "$D/analysis.pdf" "analysis.pdf written"
    assert_eq "$(head -c 5 "$D/analysis.pdf" 2>/dev/null)" "%PDF-" "it is a PDF"
    assert_no_file "$D/analysis.pdf.tmp" "no temp file left behind"
    D2="$(make_call 2026-08-14_1601-pdf-none call)"
    "$CALLREC" pdf "$D2" >/dev/null 2>&1
    assert_no_file "$D2/analysis.pdf" "no analysis.md, no PDF"
  fi
fi

# ---------------------------------------------------------------------------
if t "settings: summary language reaches the analysis prompt and the PDF"; then
  SETHOME="$WORK/sethome"; mkdir -p "$SETHOME/.local/bin"
  # stand-in claude that records each prompt it is given; nothing is sent anywhere
  cat > "$SETHOME/.local/bin/claude" <<'SH'
#!/bin/bash
cat >/dev/null
printf '%s\n=====\n' "$2" >> "$HOME/prompts.log"
case "$2" in
  Classify*) echo WORK ;;
  *) printf '## Primary points\n- נקודה\n## Action items\nאין.\n## Sentiment\nחיובי.\n' ;;
esac
SH
  chmod +x "$SETHOME/.local/bin/claude"
  RUN() { env -i HOME="$SETHOME" USER="$USER" CALLREC_DIR="$CALLREC_DIR" CALLREC_STATE="$CALLREC_STATE" \
    PATH="/opt/homebrew/bin:/usr/local/bin:$(dirname "$CALLREC"):/usr/bin:/bin:/usr/sbin:/sbin" "$CALLREC" "$@"; }
  OUT="$(RUN settings summary-language עברית 2>&1)"
  assert_contains "$OUT" "he Hebrew" "native name accepted"
  RUN settings interface-language ar >/dev/null 2>&1
  SHOW="$(RUN settings 2>&1)"
  assert_contains "$SHOW" "interface-language   ar" "interface language stored"
  assert_contains "$(RUN settings summary-language Klingon 2>&1)" "unknown language" "bad language refused"
  D="$(make_call 2026-08-14_1700-settings call)"
  for i in 1 2 3 4 5 6; do echo "[00:00:0$i] Me: line $i of a call that is long enough to be worth analysing"; done > "$D/transcript.txt"
  RUN analyze "$D" >/dev/null 2>&1
  assert_contains "$(cat "$SETHOME/prompts.log" 2>/dev/null)" "Write the whole analysis in Hebrew" "Hebrew reached the prompt"
  assert_file "$D/analysis.md" "analysis written"
  if [ -f "$D/analysis.pdf" ] || /usr/bin/python3 -c 'import os,sys;sys.exit(0 if os.path.exists("/Applications/Google Chrome.app") else 1)'; then
    assert_eq "$(head -c 5 "$D/analysis.pdf" 2>/dev/null)" "%PDF-" "Hebrew summary PDF printed"
  fi
  rm -f "$CALLREC_DIR/settings.json"
fi

# ---------------------------------------------------------------------------
if t "index: INDEX.md lists every call and is idempotent"; then
  "$CALLREC" index >/dev/null
  IDX="$(cat "$CALLREC_DIR/INDEX.md")"
  echo "$IDX" | sed 's/^/      | /'
  assert_contains "$IDX" "acme-diligence" "call listed"
  assert_contains "$IDX" "standup" "room meeting listed"
  assert_contains "$IDX" "/transcript.txt)" "links point at the transcript"
  assert_contains "$IDX" "30m" "duration rendered"
  BEFORE="$(cat "$CALLREC_DIR/INDEX.md")"
  "$CALLREC" index >/dev/null; "$CALLREC" index >/dev/null
  assert_eq "$(cat "$CALLREC_DIR/INDEX.md")" "$BEFORE" "re-running index changes nothing"
  # a hand-deleted call must vanish from the index
  rm -rf "$CALLREC_DIR/2026-08-14_1200-mixed-lang"
  "$CALLREC" index >/dev/null
  assert_not_contains "$(cat "$CALLREC_DIR/INDEX.md")" "mixed-lang" "deleted call drops out of the index"
fi

# ---------------------------------------------------------------------------
if t "status: reports idle and a stale pidfile"; then
  assert_contains "$("$CALLREC" status)" "idle" "idle when not recording"
  "$CALLREC" status >/dev/null 2>&1
  assert_eq "$?" "0" "a healthy status exits 0 (not 1 from a trailing && chain)"
  echo 999999 > "$CALLREC_STATE/callrec.pid"
  assert_contains "$("$CALLREC" status)" "STALE" "detects a dead recorder"
  "$CALLREC" fix-audio >/dev/null
  assert_no_file "$CALLREC_STATE/callrec.pid" "fix-audio clears the stale pidfile"
  assert_contains "$("$CALLREC" status)" "idle" "idle again after fix-audio"
fi

# ---------------------------------------------------------------------------
if t "fix-audio: restores the previous output device"; then
  if command -v setout >/dev/null; then
    ORIG="$(setout)"
    echo "$ORIG" > "$CALLREC_STATE/callrec.prevout"
    "$CALLREC" fix-audio >/dev/null
    assert_eq "$(setout)" "$ORIG" "output device restored to '$ORIG'"
    assert_no_file "$CALLREC_STATE/callrec.prevout" "prevout consumed"
  else
    skip "setout not on PATH"
  fi
fi

# ---------------------------------------------------------------------------
if t "prune: --audio-only keeps transcripts, --dry-run touches nothing"; then
  OLD="$(make_call 2019-01-01_0900-ancient call $(( $(date +%s) - 200*86400 )))"
  speak "$OLD/me.m4a" 0 Albert "This is an old recording."
  cp "$CALLREC_DIR/2026-08-14_1000-acme-diligence/transcript.txt" "$OLD/transcript.txt"

  DRY="$("$CALLREC" prune --older-than 90d --audio-only --dry-run 2>&1)"
  assert_contains "$DRY" "would drop audio" "dry run says what it would do"
  assert_file "$OLD/me.m4a" "dry run deleted nothing"

  OUT="$("$CALLREC" prune --older-than 90d --audio-only 2>&1)"
  assert_contains "$OUT" "dropped audio" "audio pruned"
  assert_no_file "$OLD/me.m4a" "old audio gone"
  assert_file "$OLD/transcript.txt" "transcript kept forever"
  assert_file "$OLD/meta.json" "meta kept forever"
  assert_file "$CALLREC_DIR/2026-08-14_1000-acme-diligence/me.m4a" "recent audio untouched"

  "$CALLREC" prune --older-than 90d >/dev/null 2>&1
  assert_no_file "$OLD" "full prune removes the whole old folder"
  assert_not_contains "$(cat "$CALLREC_DIR/INDEX.md")" "ancient" "index rebuilt after prune"
fi

# ---------------------------------------------------------------------------
if t "guardrails: bad input fails loudly"; then
  "$CALLREC" transcribe "$WORK/does-not-exist" >/dev/null 2>&1
  assert_eq "$?" "1" "transcribe on a missing dir exits 1"
  "$CALLREC" bogus-command >/dev/null 2>&1
  assert_eq "$?" "1" "unknown subcommand exits 1"
  assert_contains "$("$CALLREC" 2>&1)" "usage:" "bare invocation prints usage"
  D="$(make_call 2026-08-14_1300-empty call)"
  : > "$D/me.m4a"
  "$CALLREC" transcribe "$D" >/dev/null 2>&1
  assert_eq "$?" "1" "a call with only an empty track exits 1 instead of hanging"
fi

# ---------------------------------------------------------------------------
if t "gist: a slow or missing summariser never blocks indexing"; then
  D="$(make_call 2026-08-14_1400-gisttest call)"
  speak "$D/me.m4a" 0 Albert "We agreed to ship the recorder on Friday and revisit pricing next month."
  # Point at a model that does not exist, with a 3s deadline: the worst realistic case.
  START="$(date +%s)"
  CALLREC_GIST_MODEL=definitely-not-a-real-model CALLREC_GIST_TIMEOUT=3 \
    "$CALLREC" transcribe "$D" >/dev/null 2>&1
  ELAPSED=$(( $(date +%s) - START ))
  assert_file "$D/transcript.txt" "transcript still produced"
  assert_contains "$(cat "$CALLREC_DIR/INDEX.md")" "gisttest" "call is INDEXED even though the gist failed"
  GIST="$(/usr/bin/python3 -c 'import json,sys;print(repr(json.load(open(sys.argv[1])).get("gist")))' "$D/meta.json")"
  assert_eq "$GIST" "''" "failed gist is EMPTY, never invented"
  [ "$ELAPSED" -lt 120 ] && ok "pipeline bounded (${ELAPSED}s), gist cannot hang stop" \
    || bad "pipeline took ${ELAPSED}s — the gist watchdog is not working"
fi

# ---------------------------------------------------------------------------
if t "index: sub-minute calls read in seconds, not '0m'"; then
  D="$(make_call 2026-08-14_1500-shortcall call)"
  /usr/bin/python3 - "$D/meta.json" <<'EOF'
import json, sys
p = sys.argv[1]
m = json.load(open(p))
m["duration_seconds"] = 13
json.dump(m, open(p, "w"), indent=2)
EOF
  "$CALLREC" index >/dev/null
  assert_contains "$(grep shortcall "$CALLREC_DIR/INDEX.md")" "13s" "13-second call shows as 13s"
fi

printf '\n\033[1m%d passed, %d failed, %d skipped\033[0m\n' "$PASS" "$FAIL" "$SKIP"
[ "$FAIL" -eq 0 ]
