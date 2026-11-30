# Build prompt: a local call recorder + transcriber for macOS

Paste this whole thing into Claude Code (or any capable coding agent) on the target Mac.

---

## What to build

Build me a macOS tool called **callrec** that records any call happening on this computer —
**both sides of it** — and transcribes it locally into a speaker-labelled text transcript.
No bot joins the meeting. No audio leaves the machine. No subscription. No cloud API.

It must be call-platform agnostic. Zoom, Google Meet, Teams, WhatsApp, Slack huddles,
FaceTime, a phone on speaker, a YouTube video I want notes from — if it makes sound on this
Mac, it gets recorded. Achieve this by capturing **at the OS audio layer**, never by
integrating with any specific app's API.

The end-user experience I want:

```
click a dot in the menu bar → type who the call is with → talk → click again
→ a few minutes later, a notification: transcript ready in ~/Calls
```

Video calls are the primary use case, but note explicitly in the README: **audio only.**
This captures the conversation, not the screen or the video.

---

## Architecture — four replaceable pieces

Build it as small, independently understandable parts. No frameworks, no package manager
beyond Homebrew, no Xcode project. The entire recorder should be one bash script.

| Piece | Job |
|---|---|
| **BlackHole 2ch** | Virtual audio driver. macOS can only record *inputs*, and speakers are not an input — so BlackHole loops system output back in as a fake microphone. **This is the only reason recording the far side is possible at all.** |
| **ffmpeg** | Records two inputs (my mic + BlackHole) as **two separate AAC tracks from a single process**, so they share one clock. |
| **whisper.cpp** | Transcribes each track on-device, Metal-accelerated, with VAD. Auto-detects language per track. |
| **merge script** | Stitches the two transcripts back together by millisecond timestamp into `Me:` / `Them:` turns. |

Lay the repo out like this — later instructions assume these paths:

```
bin/callrec                     the recorder, one bash script
bin/merge-tracks.py             two track transcripts → one speaker-labelled transcript
bin/clean-gist.py               one clean index line out of a chatty local model
app/CallRecBar.swift            menu bar app
app/build.sh                    builds FreeCallRecorder.app with swiftc, no Xcode
audio/make-multi-output.swift   creates the Multi-Output Device via CoreAudio
audio/setout.swift              get/set the default output device
audio/setvol.swift              reach past the aggregate to the real speakers' volume
templates/Calls-CLAUDE.md       the contract dropped into ~/Calls
skills/calls/SKILL.md           Claude Code skill for searching your calls
tests/run-all.sh                unit + e2e
install.sh
```

`bin/callrec` is installed to `~/bin` but must find its sibling scripts, so resolve them
relative to the script's own location (`$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)`),
not relative to the repo — a hardcoded repo path breaks the moment it is installed.

### The single most important design decision

**Keep the mic and the system audio as SEPARATE tracks. Never mix them.**

It is tempting (and most naive implementations do this) to `amix` the two inputs into one
mono file. That is a permanent, unrecoverable loss: once mixed, no downstream step can ever
tell who spoke. Recording them separately means the track identity *is* the speaker label,
for free, with no voice-diarization model needed.

Use **one ffmpeg process with two `-map` outputs**, not two ffmpeg processes. A single
process means one SIGINT stops both tracks and they stay on the same clock, so the merge
step can trust the timestamps. Two processes drift and the merge becomes garbage.

```bash
ffmpeg -nostdin -loglevel error \
  -f avfoundation -i ":$MIC" \
  -f avfoundation -i ":$SYS" \
  -map 0:a -c:a aac -b:a 64k -ac 1 -t "$MAXSECS" "$CALLDIR/me.m4a" \
  -map 1:a -c:a aac -b:a 64k -ac 1 -t "$MAXSECS" "$CALLDIR/them.m4a" &
```

Resolve `$MIC` and `$SYS` by parsing `ffmpeg -f avfoundation -list_devices true -i ""` for
the device index matching "microphone" and "blackhole". Do not hardcode indices — they move.

---

## The audio-routing problem (and its full solution)

System audio only reaches BlackHole if the Mac's **default output device** is a
**Multi-Output Device** that fans sound to the real speakers *and* BlackHole simultaneously.

Selecting that by hand in Audio MIDI Setup before every call — and remembering to switch
back afterwards, because **the volume keys stop working while it's selected** — is exactly
the kind of friction that makes a person abandon a tool after a week.

So automate all of it. Write three small Swift CoreAudio utilities, each compiled with a
bare `swiftc -O` into `~/bin`, no Xcode:

1. **`make-multi-output [speaker-name]`** — creates the Multi-Output Device (named
   `"Call Capture"`) programmatically via `AudioHardwareCreateAggregateDevice`. Key details:
   - `kAudioAggregateDeviceIsStackedKey: 1` — a *stacked* aggregate is what CoreAudio calls
     a Multi-Output Device. Without this you get a plain aggregate, which is wrong.
   - `kAudioAggregateDeviceIsPrivateKey: 0` — so it persists and shows up in Audio MIDI Setup.
   - `kAudioAggregateDeviceMasterSubDeviceKey` = the **real hardware**, which must be the
     clock master.
   - `kAudioSubDeviceDriftCompensationKey: 1` on the BlackHole sub-device only — the virtual
     device drifts against real hardware and must be corrected.
   - Default the speaker half to the current default output device; accept an override
     argument (needed for Bluetooth headphones).
   - Be idempotent: if `"Call Capture"` already exists, print and exit 0.

2. **`setout ["<device name>"]`** — prints the current default output device with no argument;
   sets it with one. Used to switch to `"Call Capture"` on start and back on stop.

3. **`setvol "<device name>" [0.0-1.0 | +0.0625 | -0.0625]`** — gets/sets a *specific*
   device's volume. This exists because **an aggregate device exposes no volume control at
   all** — while recording, the volume keys do nothing and even
   `osascript -e "set volume output volume 40"` returns `missing value`. This utility reaches
   *past* the aggregate to the real speakers underneath, which do still have a volume knob.
   Without it, every recorded call is stuck at whatever level you happened to be at when you
   hit record. Probe both `kAudioObjectPropertyElementMain` and per-channel elements (1, 2) —
   some devices answer on one, some the other.

### Never leave the output device stuck

The single most annoying failure mode is crashing with system output left on the capture
device: audio still plays, but the volume keys are dead and the user has no idea why.
Defend against it on every path:

- Save the previous output device to `/tmp/callrec.prevout` on start; restore from it on stop.
- Restore on *every* exit path, including error paths and "not recording".
- `callrec status` warns loudly if output is on `"Call Capture"` while nothing is recording.
- `callrec fix-audio` is the one-command recovery, also exposed in the menu bar right-click.

---

## Transcription

Use `whisper-cpp` (the `whisper-cli` binary), model `ggml-large-v3-turbo.bin` (~1.6 GB,
downloaded once to `~/.cache/whisper/`).

**VAD is mandatory, not optional.** Download `ggml-silero-v5.1.2.bin` (~860 KB) too and always
pass `--vad -vm "$VAD_MODEL"`. Here is why, and do not skip this:

> Without VAD, whisper.cpp folds leading silence into the first segment and reports it at
> offset 0. A track where the other person first speaks six minutes in still says `00:00:00`
> — which makes the entire two-track timestamp merge meaningless. With VAD the offsets are
> true wall-clock (measured: 6000 ms of leading silence → reported at 5990 ms), silence is
> skipped so it runs much faster, and whisper's silence-hallucination problem largely
> disappears at the source.

Per track: convert to 16 kHz mono wav with ffmpeg, then:

```bash
whisper-cli -m "$MODEL" --vad -vm "$VAD_MODEL" -f "$wav" -l auto -oj -of "$CALLDIR/$track"
```

- `-l auto` — auto-detect language **per track**, so a bilingual call (e.g. one side Hebrew,
  one side English) transcribes each side correctly. Record what was detected into `meta.json`.
- `-oj` (JSON with offsets), **never `-otxt`** — plain text has no timestamps and cannot be merged.
- Delete the intermediate wav afterwards.
- Skip any track file under 1024 bytes rather than feeding whisper zero bytes.

---

## The merge script — three real problems it must solve

Write a Python script that takes `me=me.json them=them.json` and emits one transcript.
It also has to handle the single-track room-mode case (`room=room.json`), where there is
nothing to merge and no bleed to filter — just clean, fold, and label the turns `Room:`.
It must handle all three of these, because all three happen on real calls:

**1. Whisper hallucinates on silence.** While the far side talks, the mic track is quiet, and
turbo cheerfully invents `"Thank you."`, `"Thanks for watching!"`, `"[BLANK_AUDIO]"`, or a
stray period there. Filter: drop segments matching a noise regex (bracketed/parenthesised
markers, punctuation-only), drop segments shorter than 200 ms, and drop a known
hallucination-phrase set when the segment is under 2 s.

**2. Speaker bleed.** Unless the user wears headphones, their mic also picks up the speakers,
so the far side's words appear on **both** tracks. On a collision, **trust `them`** — the
system-audio track is a clean digital feed, the mic track is a room recording of that same
feed. Drop the `me` copy.

Detecting bleed is harder than it looks, and naive thresholds fail. Measured on a real
capture: the far side's words landed on the mic track with whisper placing them **2.4 s off**
(VAD latches onto room noise before the speech), and the garbled text read *"...and we'll
write as held hands per seat"* against a true *"...renewal price is twelve pounds per seat"*.
Character-level similarity scores near zero on that. So use **three** independent signals,
any one of which is enough:

- substring containment (only when the shorter string is ≥ 20 chars — `"Pricing?"` is a
  substring of `"let me pull up the pricing document"` and deleting that would eat a real reply)
- **content-word set containment** ≥ 0.55, normalised by the *shorter* segment — this survives
  the garbling that kills character similarity
- `difflib.SequenceMatcher` ratio ≥ 0.62

with a ±4000 ms time window, a stopword list, and a floor of **3 shared content words**
(a two-word set hits 1.0 on a single coincidence and would delete genuine speech).

> **When you write tests for anything else in this script, make the two speakers' lines
> genuinely unalike.** This filter is deliberately aggressive, and near-identical text a
> second apart is precisely what it exists to delete. A turn-ordering test using
> `"First thing entirely."` / `"Second thing entirely."` will see the mic copy correctly
> eaten as an echo and fail in a way that looks like a sorting bug. Use sentences that share
> no content words.

**3. Segment spam.** Whisper emits a segment every few seconds; a raw dump is unreadable and
expensive for an LLM to consume. Fold consecutive same-speaker segments into one paragraph.

Sort by `(start, end)` so interruptions land in the right place rather than depending on file
read order. Write atomically (tmp + `os.replace`). Stamp `languages`, `turns`, and
`bleed_segments_dropped` back into `meta.json`.

Output format:

```
[00:00:00] Me: Hi Sarah, thanks for hopping on.
[00:00:06] Them: No problem at all. Our valuation is forty million.
[00:04:12] Me: Let me come back to you on that by Friday.
```

---

## CLI surface

One bash script, `callrec`, with these subcommands:

| Command | Behaviour |
|---|---|
| `callrec start [label]` | Record a call. Creates `~/Calls/YYYY-MM-DD_HHMM-<slug>/`, switches output to `Call Capture`, starts ffmpeg, writes `meta.json` and a pidfile. |
| `callrec start -r [label]` | **Room mode**: in-person meeting, mic only. No BlackHole, no output-device switching — nothing plays through the speakers, so switching buys nothing and is needless risk. Single `room.m4a` track, `Room:` label. |
| `callrec stop` | SIGINT ffmpeg, restore the output device, then **detach** transcription. |
| `callrec transcribe <dir>` | Re-transcribe an existing call folder. |
| `callrec index` | Rebuild `~/Calls/INDEX.md` from every `meta.json`. Idempotent; self-heals if a call is deleted or renamed by hand. |
| `callrec gist <dir>` | One-line summary via a local model (see below). |
| `callrec status` | Recording? Transcriptions pending? Is the output device stuck? |
| `callrec fix-audio` | Recover after a crash: clear state, restore output device. |
| `callrec prune [--older-than 90d] [--audio-only] [--dry-run]` | Reclaim disk. |

`meta.json` is the contract between the recorder, the merge script, the indexer and the
menu bar app. Write the whole object; every consumer expects these keys:

```json
{
  "label": "acme-renewal",
  "mode": "call",
  "tracks": {"me": "me.m4a", "them": "them.m4a"},
  "started_at": "2026-08-14T14:30:00+01:00",
  "started_epoch": 1786000200,
  "ended_at": "2026-08-14T15:17:00+01:00",
  "duration_seconds": 2820,
  "languages": {"me": "en", "them": "en"},
  "turns": 84,
  "bleed_segments_dropped": 3,
  "gist": "Renewal agreed at twelve pounds per seat, contract by Friday."
}
```

Design constraints on the CLI:

- **No daemon.** State is a pidfile + a current-dir file in `/tmp`. That is enough.
- **`stop` must return in milliseconds.** Transcription is minutes of whisper for a long call.
  Running it inline froze the menu bar app and blocked starting the next call. Detach it with
  `nohup ... &`, write a `.transcribing` marker file holding the child pid, log to
  `transcribe.log`. The recording is already safely on disk, so nothing is lost if the machine
  goes down mid-transcribe — just re-run `transcribe`.
- **Stamp the `.transcribing` marker in the parent, not the child.** The child needs a moment
  to start; anything checking immediately after `stop` returns (the menu bar badge, the tests)
  would otherwise see no job and conclude there was nothing to wait for.
- **`status` sweeps stale markers** — a job killed by a reboot leaves a marker whose pid is
  gone; report it as stalled and tell the user the re-run command.
- **Handle the double-click mis-click.** Clicking the menu bar dot twice fast yields a ~250-byte
  m4a that is nothing but a container header. Left alone, that produced "transcription failed"
  and an empty folder in `~/Calls` forever. Detect it (no track over 1024 bytes), and clean up
  — but **only** remove the handful of files we ourselves created, and only when none contain
  audio. If anything unexpected is in the folder, leave it alone and say so.
- **After SIGINT, wait up to 10 s** (poll `kill -0` every 100 ms) before escalating to `-9`.
  ffmpeg needs a moment to write the mp4 moov atom; killing harder truncates the file.
- Cap recordings at 4 hours (`-t`) so a forgotten recording cannot fill the disk.
- Disambiguate collisions: two calls in the same minute with the same label get `-2`, `-3`.
- Make every path overridable by env var (`CALLREC_DIR`, `CALLREC_MODEL`, `CALLREC_VAD_MODEL`,
  `CALLREC_STATE`, `CALLREC_MAX_SECONDS`, `CALLREC_CAPTURE_DEV`, `CALLREC_DETACH`,
  `CALLREC_NO_GIST`, `CALLREC_NOTIFY`) so the tests can drive it hermetically.

---

## The gist (one-line summary per call)

After transcription, generate a ≤15-word one-line summary and store it in `meta.json`, shown
in `INDEX.md`. This is what lets an agent pick the right transcript without reading all of them.

Rules:

- Run it on a **local ollama model**. Free, offline, and consistent with the whole point —
  nothing about these calls leaves the Mac. If ollama isn't installed, skip silently.
- **It is allowed to fail.** A missing gist is fine; an invented one is not. Every failure path
  writes an **empty** gist, never a guess.
- **Hard watchdog** (default 90 s). The first ollama call after a reboot loads several GB of
  weights and can take minutes; a summary is never worth making the user wait. macOS ships no
  `timeout(1)`, so implement the watchdog manually with a background pid and a deadline loop.
- **Index BEFORE gisting.** Indexing is instant and is what makes the call findable; the gist
  is a nice-to-have that talks to a slow local model. Doing it in the other order once cost a
  call its index entry entirely because ollama was still warming up.
- **Clean the model's output aggressively** with a separate small script. Small models are
  chatty in ways you don't notice until it lands in a file. Strip, in this order:

  1. **ANSI escape codes** — ollama emits spinner and erase-line sequences *even when stdout
     is a pipe*. One version produced the gist `"...during an audio \x1b[K"`.
  2. **Carriage returns, as overwrites — not as line breaks.** A bare `\r` means *redraw this
     line*; it is how the spinner animates. Keep only what follows the **last `\r` on a
     line** and discard the rest. Converting `\r` to `\n` instead preserves every spinner
     frame and glues them onto the front of the summary (`"spinner Actual summary text."`).
     Normalise `\r\n` to `\n` **first**, so a Windows line ending is not mistaken for an
     overwrite and made to eat the line before it.
  3. `<think>...</think>` blocks, including unterminated ones (a truncated stream can leave
     the tag open forever, and everything after it is thought, not answer).
  4. `Thinking...` / `...done thinking` banner-delimited chains of thought. The very first
     run of this wrote the literal gist `"Thinking..."`.
  5. **Preamble openers — matched on structure, never on vocabulary.** Anchor on a short
     line ending in a **colon** (`"Here's a summary:"`, `"Sure! Here is the gist:"`), plus a
     separate short list of bare acknowledgements alone on a line (`Sure`, `Certainly`,
     `OK`). **Do not** match on the words themselves. A pattern like
     `(sure|...|summary|gist)\b[^.]*[:.]?$` also swallows `"Summary rejected by the board"`,
     which is a perfectly good gist — and it fails *silently*: the call simply ends up with
     no summary and nothing tells you why.
  6. Markdown bullets, headings, and wrapping quotes.

  Then take the first real **paragraph**, not the first line — ollama hard-wraps, and taking
  one line truncated a summary mid-sentence at `"...during an audio"`. Cap at 160 chars.
  **Emitting nothing is a valid result.**

---

## Menu bar app

One Swift file, built with a bare `swiftc -O` into `~/Applications/FreeCallRecorder.app`. No Xcode, no
storyboard, no dependencies. Hand-write the `Info.plist` with `LSUIElement: true` (menu-bar
only, no Dock icon), `LSMinimumSystemVersion` 13.0, and `NSMicrophoneUsageDescription`.

Behaviour:

- Left-click the dot → modal asking for a call name (pre-filled with the last one used, saved
  to `~/.callrec-last-project`) plus an **"In-person meeting (mic only)"** checkbox → starts
  recording. Icon becomes a red stop button with a running `M:SS` timer.
- Left-click again → stops. Icon returns to idle; an orange waveform badge with a count shows
  how many transcriptions are still running in the background.
- Right-click → speaker volume readout + up/down (via `setvol`), Open `~/Calls`, Fix audio, Quit.
- `codesign --force --sign - --identifier <stable.bundle.id>` — a **stable ad-hoc identity** so
  macOS keeps the microphone permission grant across rebuilds. Without a stable identifier the
  user re-approves the mic every single build.

Five hard-won implementation rules for the app — do not skip any:

1. **Never use a `Pipe` for shell output. Redirect to a file.** `callrec start` backgrounds
   ffmpeg, which inherits whatever file descriptors it is given and holds them for the whole
   recording. With a `Pipe`, `readDataToEndOfFile()` never returns (the write end stays open),
   so pressing "Start recording" beachballs the app forever while ffmpeg happily records in
   the background with no way to stop it. A file descriptor can be inherited all day without
   blocking anyone.
2. **Read state from disk, never from memory.** Ask `callrec status` on every click. An app
   that trusts its own in-memory `state` is wrong the moment the two diverge — quit and
   relaunch (or add it as a login item, or start a recording from the terminal) and the menu
   bar says "idle" while ffmpeg is very much running. Clicking to stop then calls `start()`,
   which is refused with "already recording", so the recording keeps going and the button
   looks dead.
3. **Never block the main thread.** `callrec start` probes audio devices with ffmpeg, which
   takes a couple of seconds. Show the recording state optimistically, run the command on a
   background queue, then correct from the real result — and if `callrec` refused (no
   BlackHole, already recording), drop back to idle and show the error instead of sitting
   there with a red dot over a recording that never started.
4. **On relaunch, restore the true elapsed time** from `meta.json.started_epoch` instead of
   restarting the timer at zero.
5. **No completion modal.** It would fire only after whisper finishes — many minutes after the
   user clicked stop, by which time they are in another meeting and a modal stealing focus is
   the last thing they want. Post a system notification from the detached job instead.

Add the app as a **login item** during install (opt-out via env var). A recorder you have to
remember to launch is a recorder you forget to launch, and you only notice on the call you
most wanted kept.

---

## Make the output agent-readable

Store one folder per call — not loose files in one directory:

```
~/Calls/
  INDEX.md                              ← start here
  CLAUDE.md                             ← the format contract
  2026-08-14_1430-acme-diligence/
    transcript.txt                      ← the thing to read
    meta.json                           ← label, mode, duration, languages, gist, turns
    me.m4a  them.m4a                    ← raw audio (prunable)
    me.json them.json                   ← raw whisper output
```

Drop a **`CLAUDE.md` into `~/Calls`** at install time (don't clobber local edits on re-run).
It is what makes a fresh agent session able to use these transcripts without being told
anything. It must state: read `INDEX.md` first (a few KB) then only the transcript you need;
never read the `.m4a` or per-track `.json`; the folder/filename convention; the transcript
format; and — most importantly — **what these transcripts are not**:

- Speaker labels are **track-based, not voice-based**. `Them:` never distinguishes between two
  people. A four-person Zoom is still just `Them:`. Never attribute a quote to a named
  individual unless the transcript itself makes it unambiguous.
- **Words are sometimes wrong.** Names, numbers and currency are the usual casualties. If a
  figure matters, say it came from a transcript and may be misheard rather than stating it
  as fact.
- **The gist was written by a small local model.** It is a search aid, never a source.
- A gap is silence or a filter, not necessarily a gap in the call.
- **Privacy:** never copy transcript content anywhere it leaves this machine — commit message,
  PR, published artifact, web request — without the user asking for that specific thing. These
  are recordings of other people who did not agree to have their words syndicated.

Also install a **Claude Code skill** at `~/.claude/skills/calls/SKILL.md` so that "what did we
decide with Acme?" routes to the index instead of a filesystem crawl. Its description should
trigger on any reference to a call, meeting, or conversation. Its procedure: read `INDEX.md` →
`grep -ril "<term>" ~/Calls --include=transcript.txt` if the request is vague → read only the
matching transcripts → **answer with the timestamp and the call folder** so the user can jump
to the moment. Carry the same accuracy and privacy rules as above, plus: **if you can't find a
call, say so — do not reconstruct a plausible-sounding meeting. It very likely just wasn't
recorded.**

---

## Installer

One idempotent `install.sh`, safe to re-run:

1. `brew install ffmpeg whisper-cpp`; `brew install --cask blackhole-2ch` then
   `sudo killall coreaudiod`.
   **BlackHole is a `.pkg` and needs real sudo on a real tty.** When the installer is driven by
   an agent or any non-tty that fails — **do not abort the whole install over it.** Everything
   except far-side capture still works. Print the exact command for the user to run by hand
   and carry on.
2. Download both models to `~/.cache/whisper/` if absent (transcription + VAD).
3. `install -m 755` the scripts into `~/bin`; `swiftc -O` the three audio utilities into `~/bin`;
   add `~/bin` to PATH in `.zshrc` if missing.
4. Create the `Call Capture` device; tolerate failure if BlackHole isn't in place yet.
5. Create `~/Calls`, copy in `CLAUDE.md` (only if absent), build the initial index.
6. Install the Claude skill.
7. Build the menu bar app.
8. Add it as a login item (opt-out env var); if the AppleScript fails, print manual instructions.
9. Print a short usage summary and warn that the first recording will ask for microphone
   permission.

---

## Tests

Write a real test suite, runnable with one command:

- **Unit tests** for the merge logic (bleed detection, hallucination filtering, folding,
  sorting, timestamp formatting) and for the gist cleaner (every chatty-model pathology listed
  above — including a gist that legitimately *begins with the word* "Summary", and a spinner
  animation of several `\r`-separated frames) — synthetic, fast, no audio hardware.
- **An e2e test** that exercises real ffmpeg, real whisper.cpp and the real model, using macOS
  `say` to synthesise speech into files. No live call needed.

  **Its single most valuable assertion is the VAD one.** Build the `them` track as *6 seconds
  of silence followed by speech*, then assert its first turn is **not** `00:00:00`. That one
  check catches the failure the entire two-track design rests on, and nothing else in the
  suite covers it. Also assert: both speaker labels appear, no `[BLANK_AUDIO]` leaks through,
  turns are sorted by start time, the intermediate `.wav` files are cleaned up, and
  `meta.json` comes back stamped with `turns`, `languages` and `bleed_segments_dropped`.
- **A lifecycle test** against the real microphone — but **skip rather than fail** when no mic
  is visible (CI, no permission grant).
- Gotcha to encode: `ffmpeg -list_devices` always exits non-zero, so under `set -o pipefail` a
  `ffmpeg | grep` check reports "no microphone" even when grep matched. Capture into a variable
  first, then grep.

---

## Documentation

Write a README that leads with what it does and why it exists (every meeting-notes product
puts a bot in your call and your audio on their servers, and it breaks the moment you're on
WhatsApp instead of Zoom). Include the four-piece table, install, usage, the file layout, and
an honest **Notes and limits** section covering:

- **Consent.** Recording laws vary — some jurisdictions are one-party, some all-party. Tell
  people you're recording. This tool makes it easy to be a good actor; it doesn't make it
  legal to be a bad one.
- Volume keys don't work while recording (Multi-Output Device limitation) — set the level first.
- `Them:` is one label for everyone on the far end. Real per-person diarization needs a voice
  model (pyannote/whisperX) and is not built in.
- Wear headphones if you can; the bleed filter is a fallback, not hearing it at all is better.
- Bluetooth headphones: pass them as the speaker half when creating the device, or you capture
  silence.
- VAD is required, not optional (with the reason).
- Apple Silicon assumed (Metal); runs on Intel, slower.
- **Audio only — no video or screen capture.**

---

## Style

Comment the *why*, not the *what* — specifically, leave a comment at every place where the
obvious implementation is wrong, explaining what actually happened. Most of the value in this
codebase is those notes. Keep it small: the recorder should be well under 500 lines of bash,
the menu bar app under 400 lines of Swift, and the whole thing should have no dependencies a
person can't `brew install` in one line. MIT license.

---

## A note on filters, since this codebase has two of them

Both the bleed filter and the gist cleaner are *filters that delete input*, and both got the
same thing wrong in different files: **matching on content rather than on structure fails
silently on legitimate input.** The bleed filter matched loose word overlap and ate a real
reply (`"Pricing?"`); the gist cleaner matched the word "summary" and ate a real gist
(`"Summary rejected by the board"`). In both cases nothing errored — the output was just
quietly missing.

When you write anything here that drops data: match on structure, demand a minimum of
evidence before deleting, and prefer keeping a bad row over dropping a good one.
