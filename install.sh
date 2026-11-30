#!/bin/bash
# FreeCallRecorder installer. Idempotent — safe to re-run.
set -euo pipefail
cd "$(dirname "$0")"
BIN="$HOME/bin"
CACHE="$HOME/.cache/whisper"
CALLS="${CALLREC_DIR:-$HOME/Calls}"

echo "==> dependencies"
command -v brew >/dev/null || { echo "install Homebrew first: https://brew.sh"; exit 1; }
for f in ffmpeg whisper-cpp; do
  brew list --formula "$f" >/dev/null 2>&1 || brew install "$f"
done
BLACKHOLE_OK=1
# The driver on disk is what matters, not how it got there: a BlackHole installed from its
# own .pkg is invisible to `brew list`, and reinstalling it would ask for sudo for nothing.
[ -d /Library/Audio/Plug-Ins/HAL/BlackHole2ch.driver ] \
  || brew list --cask blackhole-2ch >/dev/null 2>&1 || {
  echo "--> installing BlackHole 2ch (asks for your password, then restarts CoreAudio)"
  # ponytail: this is a .pkg, so it needs real sudo on a real terminal. When install.sh is
  # driven by an agent or any non-tty, that fails — don't abort the whole install over it,
  # everything except far-side capture still works.
  if brew install --cask blackhole-2ch; then
    sudo killall coreaudiod || true
    sleep 2
  else
    BLACKHOLE_OK=0
    echo "   ! BlackHole needs an interactive password. Run this yourself, then re-run install.sh:"
    echo "       brew install --cask blackhole-2ch && sudo killall coreaudiod"
  fi
}

echo "==> whisper models"
mkdir -p "$CACHE"
# transcription model (~1.6GB, once)
MODEL="$CACHE/ggml-large-v3-turbo.bin"
[ -f "$MODEL" ] || curl -L --progress-bar -o "$MODEL" \
  https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo.bin
# VAD model (~860KB). Not optional: without it whisper folds leading silence into the
# first segment and reports it at offset 0, which makes the two-track merge meaningless.
VAD="$CACHE/ggml-silero-v5.1.2.bin"
[ -f "$VAD" ] || curl -L --progress-bar -o "$VAD" \
  https://huggingface.co/ggml-org/whisper-vad/resolve/main/ggml-silero-v5.1.2.bin

echo "==> cli"
mkdir -p "$BIN"
install -m 755 bin/callrec "$BIN/callrec"
install -m 755 bin/merge-tracks.py "$BIN/merge-tracks.py"
install -m 755 bin/clean-gist.py "$BIN/clean-gist.py"
install -m 755 bin/analyze-call.py "$BIN/analyze-call.py"
install -m 755 bin/render-pdf.py "$BIN/render-pdf.py"
install -m 755 bin/callrec-settings.py "$BIN/callrec-settings.py"
install -m 644 bin/callrec-strings.json "$BIN/callrec-strings.json"
swiftc -O audio/setout.swift -o "$BIN/setout"
# volume control that reaches past the capture aggregate to the real speakers
swiftc -O audio/setvol.swift -o "$BIN/setvol"
swiftc -O audio/make-multi-output.swift -o "$BIN/callrec-mkmulti"
case ":$PATH:" in
  *":$BIN:"*) ;;
  *) echo 'export PATH="$HOME/bin:$PATH"' >> "$HOME/.zshrc"; echo "   added ~/bin to PATH in .zshrc" ;;
esac

echo "==> audio routing"
"$BIN/callrec-mkmulti" || echo "   (skipped — install BlackHole, then re-run: callrec-mkmulti)"

echo "==> ~/Calls"
mkdir -p "$CALLS"
# ponytail: the contract file is what makes a fresh Claude session able to read these
# transcripts without being told where anything is. Don't clobber local edits.
if [ ! -f "$CALLS/CLAUDE.md" ]; then
  cp templates/Calls-CLAUDE.md "$CALLS/CLAUDE.md"
else
  echo "   CLAUDE.md exists, leaving it alone"
fi
"$BIN/callrec" index >/dev/null

echo "==> claude skill"
SKILL="$HOME/.claude/skills/calls"
mkdir -p "$SKILL"
install -m 644 skills/calls/SKILL.md "$SKILL/SKILL.md"

echo "==> menu bar app"
# The app was called CallRec.app before it became FreeCallRecorder. Quit and remove the
# old one, and its login item, so two copies never fight over the menu bar.
OLD_APP="$HOME/Applications/CallRec.app"
if [ -d "$OLD_APP" ]; then
  pgrep -x CallRec >/dev/null && osascript -e 'tell application "CallRec" to quit' >/dev/null 2>&1 || true
  osascript -e 'tell application "System Events" to delete login item "CallRec"' >/dev/null 2>&1 || true
  rm -rf "$OLD_APP"
  echo "   removed the old CallRec.app"
fi
# Quit a running copy first, or `open` below just re-activates the old process and its code.
# (Only if running: `tell application` would otherwise launch it just to quit it.)
if pgrep -x FreeCallRecorder >/dev/null; then
  osascript -e 'tell application "FreeCallRecorder" to quit' >/dev/null 2>&1 || true
  for _ in 1 2 3 4 5 6 7 8 9 10; do pgrep -x FreeCallRecorder >/dev/null || break; sleep 0.5; done
  # Still there: stop it. Safe -- recording is done by ffmpeg, not by the app process.
  pkill -x FreeCallRecorder 2>/dev/null || true
  for _ in 1 2 3 4 5 6; do pgrep -x FreeCallRecorder >/dev/null || break; sleep 0.5; done
fi
bash app/build.sh
# Start it now: a fresh install should show the dot, and an upgrade just quit the old app.
open "$HOME/Applications/FreeCallRecorder.app" 2>/dev/null || true

# ponytail: a recorder you have to remember to launch is a recorder you forget to launch,
# and you only notice on the call you most wanted kept. Opt out with CALLREC_NO_LOGIN_ITEM=1.
if [ "${CALLREC_NO_LOGIN_ITEM:-0}" != 1 ]; then
  APP="$HOME/Applications/FreeCallRecorder.app"
  if osascript -e 'tell application "System Events" to get the name of every login item' 2>/dev/null \
     | tr ',' '\n' | grep -qx ' *FreeCallRecorder'; then
    echo "   already a login item"
  elif osascript -e "tell application \"System Events\" to make login item at end with properties {path:\"$APP\", hidden:false, name:\"FreeCallRecorder\"}" >/dev/null 2>&1; then
    echo "   added to login items (starts with your Mac)"
  else
    echo "   could not add a login item — add FreeCallRecorder.app by hand in"
    echo "   System Settings → General → Login Items, or grant Automation access to System Events"
  fi
fi

cat <<'EOF'

Done.

  open ~/Applications/FreeCallRecorder.app   # menu bar dot: click, name the call, record
  callrec start <name>  / callrec stop   # same thing from the terminal
  callrec start -r <name>                # in-person meeting, mic only
  callrec status                         # recording? output device stuck?
  callrec fix-audio                      # recover after a crash

First recording will ask for microphone permission. Say yes.
Ask Claude "what did we decide on my last call?" — it reads ~/Calls/INDEX.md.
EOF
