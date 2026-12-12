# Speech fixtures for the Windows CI

`me.wav` and `them.wav`: the two tracks of one made-up call, 16 kHz mono 16-bit PCM, 8.1 s
each, 259,244 bytes each. Synthetic voices (macOS `say`), so no real person is recorded.

| Time | Track | Voice | Words |
|---|---|---|---|
| 0.2 s | me | Samantha | "Good morning, thanks for calling." |
| 2.1 s | them | Daniel | "Hello, the report is finished." |
| 4.1 s | me | Samantha | "Great, please send it on Friday." |
| 6.1 s | them | Daniel | "Sure, I will email it tonight." |

`them.wav` opens with 2.1 s of silence. That is the point: only with VAD (silero) does whisper
stamp the far side at 00:00:02; without it, it stamps it at 00:00:00 and the merged transcript
puts Them before Me. `windows/tests/ci_checks.py` asserts Me first, Them at >= 1 s, and lines
in time order. The words of the two tracks share nothing but stop words, so the bleed filter
in `merge-tracks.py` has nothing to drop.

What whisper actually makes of them (whisper.cpp 1.9.6 on a Mac, `--vad`, silero v5.1.2):
each track comes back as ONE segment covering both of its sentences (whisper joins a speaker's
VAD chunks into one window), so the merged transcript is two lines, Me at 00:00:00 and Them
at 00:00:02 -- not four alternating lines. Checked with large-v3-turbo and tiny:

    [00:00:00] Me: Good morning. Thanks for calling. Great. Please send it on Friday.
    [00:00:02] Them: Hello, the report is finished. Sure, I will email it tonight.

CI converts them to `me.m4a` / `them.m4a` with the recorder's own settings (AAC 64k mono)
before `callrec transcribe`; m4a copies are not committed, to keep the fixtures small.

## How they were made (macOS, ffmpeg 7+)

```bash
set -euo pipefail
OUT="windows/tests/fixtures"; W=$(mktemp -d)
trim="silenceremove=start_periods=1:start_threshold=-50dB,areverse,silenceremove=start_periods=1:start_threshold=-50dB,areverse"
say -v Samantha -r 200 -o "$W/me1.aiff"   "Good morning, thanks for calling."
say -v Daniel   -r 200 -o "$W/them1.aiff" "Hello, the report is finished."
say -v Samantha -r 200 -o "$W/me2.aiff"   "Great, please send it on Friday."
say -v Daniel   -r 200 -o "$W/them2.aiff" "Sure, I will email it tonight."
# me: 0.2 s and 4.1 s; them: 2.1 s and 6.1 s; both tracks 8.1 s long
mix() {  # out first-phrase first-ms second-phrase second-ms
  ffmpeg -nostdin -loglevel error -y -i "$W/$2.aiff" -i "$W/$4.aiff" -filter_complex \
    "[0]$trim,adelay=$3[a];[1]$trim,adelay=$5[b];[a][b]amix=inputs=2:normalize=0,apad=whole_dur=8.1" \
    -ar 16000 -ac 1 -c:a pcm_s16le -map_metadata -1 -fflags +bitexact "$OUT/$1.wav"
}
mix me   me1   200  me2   4100
mix them them1 2100 them2 6100
rm -rf "$W"
```

Run it with `bash` (it is a bash script). `say` output differs between macOS versions, so a
re-run makes similar, not byte-identical, files.
