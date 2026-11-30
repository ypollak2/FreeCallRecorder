#!/bin/bash
# Every test: unit (fast, synthetic) then e2e (real ffmpeg, real whisper, real model).
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RC=0

for suite in test_merge.py test_clean_gist.py test_analyze.py test_render_pdf.py test_settings.py; do
  printf '\n\033[1m══ %s ══\033[0m\n' "$suite"
  /usr/bin/python3 "$HERE/$suite" 2>&1 | tail -4 || RC=1
  [ "${PIPESTATUS[0]}" -eq 0 ] || RC=1
done

printf '\n\033[1m══ e2e.sh ══\033[0m\n'
PATH="$HOME/bin:$PATH" bash "$HERE/e2e.sh" || RC=1

# Needs microphone permission for this terminal; skip rather than fail without it.
printf '\n\033[1m══ lifecycle.sh (real microphone) ══\033[0m\n'
# ponytail: ffmpeg always exits non-zero after listing devices, so under `pipefail` a
# `ffmpeg | grep` test reports "no microphone" even when grep matched. Capture, then grep.
DEVICES="$(ffmpeg -f avfoundation -list_devices true -i "" 2>&1 || true)"
if grep -qi 'microphone' <<<"$DEVICES"; then
  PATH="$HOME/bin:$PATH" bash "$HERE/lifecycle.sh" || RC=1
else
  printf '\033[33m~ skipped: no microphone visible to ffmpeg\033[0m\n'
fi

[ "$RC" -eq 0 ] && printf '\n\033[32m\033[1mALL SUITES PASSED\033[0m\n' \
                || printf '\n\033[31m\033[1mFAILURES\033[0m\n'
exit "$RC"
