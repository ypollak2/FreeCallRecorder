<div align="center">

<img src="docs/images/logo.svg" width="96" alt="FreeCallRecorder logo">

# FreeCallRecorder

**Record any call on your Mac — both sides — transcribe it on your own machine, and get a
summary PDF: what mattered, who owes what, and how it went.**

No bot joins the meeting. No subscription. Your audio never leaves your computer.

[![macOS](https://img.shields.io/badge/macOS-13%2B-1d1d1f?logo=apple&logoColor=white)](#install)
[![Transcription](https://img.shields.io/badge/transcription-on--device-34c759)](#privacy)
[![Languages](https://img.shields.io/badge/languages-27-0a84ff)](#languages)
[![License: MIT](https://img.shields.io/badge/license-MIT-ff9f0a)](LICENSE)

[Install](#install) · [Use](#use) · [The summary](#the-summary) · [Languages](#languages) ·
[Privacy](#privacy) · [Claude Code](#works-with-claude-code) · [How it works](#how-it-works)

</div>

---

```
click the dot  →  name the call  →  talk  →  click again  →  transcript + summary PDF
```

It doesn't care what you're calling on: Zoom, Meet, Teams, WhatsApp, Slack, a phone on
speaker, a lecture video. If it makes sound on your Mac, it gets recorded.

<p align="center">
  <img src="docs/images/summary-sample.png" width="640" alt="A sample summary PDF: primary points, an action-items table, sentiment, objections and next steps">
  <br><sub>A summary PDF, from a made-up sales call.</sub>
</p>

## Why

Meeting-notes products all work the same way: a bot joins your call, your audio goes to
their servers, and you pay every month. That breaks the moment you're on WhatsApp instead of
Zoom, and it's an awkward thing to announce at the start of a private conversation.

Your memory of a conversation is a reconstruction. A transcript is not. That matters for an
interview, a supplier call, a doctor's appointment, or anything where someone's exact words
are worth more than your summary of them.

## What you get

| Feature | What it means |
|---|---|
| 🎙️ **Both sides, separately** | Your mic and the other side are recorded as two tracks, so the transcript says who spoke: `Me:` / `Them:`. |
| 🔒 **On-device transcription** | [whisper.cpp](https://github.com/ggerganov/whisper.cpp) on Apple Silicon (Metal). No audio is uploaded, ever. |
| 🌍 **27 languages, auto-detected** | From English, Hebrew and Arabic to Chinese, Japanese and Hindi. No setting needed per call. |
| 📄 **Summary PDF** | Primary points, an action-items table (owner, task, deadline, agreed?) and sentiment, plus sections that fit the kind of call. |
| 🗂️ **Your files, plain text** | One folder per call, an index, and the transcript as text you can grep. |
| 🖱️ **One-click menu bar app** | Click to record, click to stop. Settings for the summary language and the app's language. |
| 🤖 **Claude Code ready** | Ask "what did we decide with Acme?" and it reads the index, not every file. |

## Install

**macOS** (Apple Silicon recommended)

```bash
git clone https://github.com/ypollak2/FreeCallRecorder.git
cd FreeCallRecorder && ./install.sh
```

The installer is safe to re-run. It:

- installs `ffmpeg`, `whisper-cpp` and the BlackHole audio driver with Homebrew;
- downloads the speech model (~1.6 GB, once);
- creates the `Call Capture` audio device;
- builds **FreeCallRecorder.app** into `~/Applications` and adds it to your login items.

BlackHole asks for your password once.

| Needed for | What |
|---|---|
| Recording + transcripts | [Homebrew](https://brew.sh). The installer handles the rest. |
| Summaries | [Claude Code](https://claude.com/claude-code), installed and logged in (`claude`). Without it you still get transcripts. |
| Summary PDF | Google Chrome, Chromium, Edge or Brave. The PDF is printed locally. |
| One-line index gist | Optional: [Ollama](https://ollama.com) with a small model. |

## Use

**Menu bar.** Click the dot, type a short name for the call, and talk. The dot turns red
with a timer. Click again to stop. Transcription runs in the background, and a notification
tells you when the transcript and summary are ready. **Right-click** the dot for:

- **Open latest summary PDF**
- **Open recordings folder**
- **Settings** › *Summary language* · *Interface language*
- volume control and *Fix audio*

**Terminal.** Same thing, scriptable. The command is `callrec`:

```bash
callrec start acme-renewal       # → ~/Calls/2026-11-20_1400-acme-renewal/
callrec start -r offsite         # in-person meeting: mic only
callrec stop                     # stop, transcribe, summarise, index
callrec analyze <dir>            # write the summary for one call (--force to redo it)
callrec pdf <dir>                # (re)print its PDF
callrec settings                 # show languages
callrec settings summary-language he
callrec settings interface-language fr
callrec status                   # recording? is the output device stuck?
callrec fix-audio                # recover after a crash
callrec prune --older-than 90d --audio-only
```

Each call gets its own folder:

```
~/Calls/2026-11-20_1400-acme-renewal/
  analysis.pdf      the summary, for you
  analysis.md       the same summary as Markdown, for search and agents
  transcript.txt    [00:00:00] Me: …  /  [00:00:06] Them: …
  meta.json         date, duration, languages, call type
  me.m4a them.m4a   the two raw tracks
```

## The summary

Every call is first classified as **interview**, **work**, **sales**, **personal** or
**other**. Every summary then opens with the same three sections:

- **Primary points**: the three to seven things that mattered, with timestamps.
- **Action items**: owner, task, deadline, and whether the owner actually agreed. It
  writes *unassigned* or *vague* rather than guessing.
- **Sentiment**: overall, for you, for the other side, and where the tone shifted. It
  reads only the words, so it says *unclear* rather than invent a mood.

The sections after that depend on the type. An interview gets the questions asked, the
competencies probed and the ones skipped. A work call gets decisions, blockers and loose
ends. A sales call gets objections, whether each was resolved, and the next steps.

A summary is a machine reading of a machine transcript, so it cites timestamps and flags
names and numbers that may be misheard. If the model fails or times out, nothing is written;
an absent summary is honest, an invented one is not.

## Languages

English · עברית · हिन्दी · Français · Español · Italiano · العربية · 中文 · 日本語 · 한국어 ·
Deutsch · Português · Русский · Türkçe · Nederlands · Polski · Українська · Tiếng Việt ·
Bahasa Indonesia · ไทย · বাংলা · தமிழ் · Svenska · Ελληνικά · Čeština · Română · Magyar

| | Setting | Default |
|---|---|---|
| **Call language** | *Settings › Call language*, or `callrec settings call-language …` | **Automatic**: detected per side |
| **Summary language** | *Settings › Summary language*, or `callrec settings summary-language …` | English |
| **App language** | *Settings › Interface language*, or `callrec settings interface-language …` | English |

Each side of the call is transcribed in the language it was spoken in, and every one of the
27 is tested with a real voice. A Hebrew call can come with an English summary, or the other
way round. Quotes keep the speaker's original words, with a translation. Hebrew and Arabic
run right to left in both the PDF and the menus.

Leave **Call language** on *Automatic* unless whisper gets your language wrong. Set it, and
any side detected as neither English nor that language is transcribed again in it. That is
needed for **Bengali**, which whisper otherwise hears as Hindi. Tamil and Bengali
transcripts have more spelling errors than the others.

The translations of the app and PDF were written and reviewed by AI models, not native
speakers. Corrections are welcome.

## Privacy

| Stays on your Mac | Leaves your Mac |
|---|---|
| All audio | The transcript of a non-personal call, sent to Claude to write the summary |
| Transcription | For a personal call, only a short excerpt, used to classify it |
| The PDF, the index, the gist (local Ollama) | |

- **Personal calls are never summarised.** Override per call with
  `callrec analyze <dir> --include-personal`.
- **`CALLREC_NO_ANALYZE=1` turns automatic summaries off**, so nothing leaves your Mac unless
  you run `callrec analyze` yourself.
- **Consent.** Recording laws differ: some places need one party's consent, some need
  everyone's. Tell people you're recording.

## Works with Claude Code

`~/Calls` carries its own map, so an agent needs no explaining:

- **`INDEX.md`** has one line per call: date, duration, name, gist, and links to the
  transcript and summary.
- **`CLAUDE.md`** is the format contract, plus the limits: `Them:` is a side, not a person,
  and names can be misheard.
- **`skills/calls`** is a Claude Code skill, so "action items from my call with Acme"
  goes straight to the right file.

## How it works

| Piece | Job |
|---|---|
| **BlackHole 2ch** | A virtual audio driver. macOS can only record inputs, and your speakers are an output, so BlackHole loops system audio back in. |
| **ffmpeg** | Records your mic and BlackHole as two separate tracks, from one process, on one clock. |
| **whisper.cpp** | Transcribes each track on-device, with voice-activity detection and automatic language detection. |
| **merge-tracks.py** | Stitches the two tracks into `Me:` / `Them:` turns. It drops speaker echo and whisper's silence hallucinations. |
| **analyze-call.py** | Classifies the call and writes the summary with Claude. |
| **render-pdf.py** | Turns the summary into a styled PDF with a local browser, offline. |

System audio only reaches BlackHole while your output is the **Call Capture** device
(speakers + BlackHole). FreeCallRecorder switches to it when you start and back when you stop.

<details>
<summary><b>Notes and limits</b></summary>

- **`Them:` is everyone on the far end.** Separating by track tells you which *side* spoke,
  not which *person*.
- **Wear headphones if you can.** Otherwise your mic hears your speakers. Duplicates are
  detected and dropped, but not hearing them at all is better.
- **Volume keys don't work while recording** (a macOS Multi-Output limitation). Use the
  menu bar's volume items, or set the level before you start.
- **Bluetooth headphones:** create the device with your headphones as the speaker half
  (`callrec-mkmulti "<name>"`), or you'll capture silence.
- **Language is detected once per side,** from its opening. A side that switches language
  mid-call may come out garbled after the switch.
- **Long calls:** the summary reads the first ~24k and last ~12k characters of the
  transcript, because the middle is cut for length.
- **Apple Silicon assumed** (Metal). Intel works, slower.

</details>

<details>
<summary><b>Configuration</b></summary>

| Variable | Effect |
|---|---|
| `CALLREC_NO_ANALYZE=1` | No automatic summaries; nothing leaves your Mac unless you run `callrec analyze` |
| `CALLREC_NO_PDF=1` | Summaries as Markdown only |
| `CALLREC_ANALYSIS_LANG=…` | Summary language for this run, overriding the setting (any language name) |
| `CALLREC_CALL_LANG=…` | Call language for this run (a code such as `bn`, or `auto`), overriding the setting |
| `CALLREC_URDU_AS_HINDI=0` | Keep whisper's Urdu detection, rather than redoing it as Hindi |
| `CALLREC_PDF_BROWSER=…` | Path to the browser that prints the PDF |
| `CALLREC_DIR=…` | Where calls are stored (default `~/Calls`) |
| `CALLREC_GIST_MODEL=…` | Ollama model for the index gist |

</details>

<details>
<summary><b>Project layout</b></summary>

```
bin/callrec                    the recorder, one bash script
bin/merge-tracks.py            two track transcripts → one labelled transcript
bin/analyze-call.py            classify a call, write its summary
bin/render-pdf.py              summary → styled PDF
bin/callrec-settings.py        summary / interface language settings
bin/callrec-strings.json       every interface and PDF string, in 27 languages
bin/clean-gist.py              one clean index line out of a chatty local model
app/CallRecBar.swift           the menu bar app: one file, swiftc, no Xcode
audio/*.swift                  the Call Capture device, output switching, volume
templates/Calls-CLAUDE.md      the contract dropped into ~/Calls
skills/calls/SKILL.md          Claude Code skill
docs/BUILD-PROMPT.md           a spec detailed enough to rebuild it from scratch
tests/run-all.sh               unit, end-to-end (real whisper) and hardware tests
```

The end-to-end tests make speech with macOS `say`, in all 27 languages, and run real
ffmpeg and whisper.cpp on it, so no live call is needed. No test ever sends a transcript
anywhere.

</details>

## License

[MIT](LICENSE).
