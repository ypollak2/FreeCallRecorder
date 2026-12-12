<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/banner-dark.svg">
  <img src="docs/images/banner-light.svg" width="860" alt="FreeCallRecorder — record any call on your Mac, transcribed on-device, summarised in a PDF">
</picture>

<br>

[![macOS 13+](https://img.shields.io/badge/macOS-13%2B-1d1d1f?style=flat-square&logo=apple&logoColor=white)](#-quick-start)
[![On-device transcription](https://img.shields.io/badge/transcription-on--device-34c759?style=flat-square)](#-privacy)
[![27 languages](https://img.shields.io/badge/languages-27-0a84ff?style=flat-square)](#-languages)
[![MIT](https://img.shields.io/badge/license-MIT-ff9f0a?style=flat-square)](LICENSE)

**No bot joins the meeting · No subscription · Your audio never leaves your Mac**

[Quick start](#-quick-start) · [What you get](#-what-you-get) · [Languages](#-languages) ·
[Privacy](#-privacy) · [How it works](#%EF%B8%8F-how-it-works) · [CLI](#-command-line)

</div>

---

Zoom, Meet, Teams, WhatsApp, a phone on speaker — if it makes sound on your Mac,
FreeCallRecorder records **both sides**, transcribes them **on your machine**, and hands you a
**summary PDF**: what mattered, who owes what, and how the conversation went.

<table>
<tr>
<td width="50%" valign="top">

<img src="docs/images/summary-sample.png" alt="A summary PDF with primary points, an action-items table, sentiment, objections and next steps">
<p align="center"><sub>The summary PDF, from a made-up sales call</sub></p>

</td>
<td width="50%" valign="top">

<img src="docs/images/menu.svg" alt="The menu bar app: open the latest summary, open the recordings folder, and Settings for summary, interface and call language">
<p align="center"><sub>One dot in the menu bar. Right-click for summaries and settings</sub></p>

</td>
</tr>
</table>

## 🚀 Quick start

```bash
git clone https://github.com/ypollak2/FreeCallRecorder.git
cd FreeCallRecorder && ./install.sh
```

1. **Click the dot** in the menu bar and give the call a short name.
2. **Talk.** The dot turns red with a timer.
3. **Click again.** A notification tells you when the transcript and summary PDF are ready.

The installer is safe to re-run. It installs `ffmpeg`, `whisper-cpp` and the BlackHole audio
driver with Homebrew (BlackHole asks for your password once), downloads the speech model
(~1.6 GB, once), creates the *Call Capture* audio device, and adds **FreeCallRecorder.app** to
your login items.

| You'll need | For |
|---|---|
| A Mac with [Homebrew](https://brew.sh) (Apple Silicon recommended) | Recording and transcripts |
| [Claude Code](https://claude.com/claude-code), installed and logged in | Summaries. Without it you still get transcripts |
| Chrome, Chromium, Edge or Brave | Printing the summary PDF, locally |
| [Ollama](https://ollama.com) with a small model *(optional)* | A one-line gist per call in the index |

## 🪟 Windows

Windows 10 (1803 or later) or 11 on an x64 PC. Double-click `windows\install.cmd`, or:

```bat
git clone https://github.com/ypollak2/FreeCallRecorder.git
cd FreeCallRecorder && windows\install.cmd
```

The installer is safe to re-run and needs no admin rights. It finds a 64-bit Python 3.9–3.13
(or installs Python 3.12 for you only, with winget or from python.org), makes a private venv in
`%LOCALAPPDATA%\FreeCallRecorder` with the pinned packages from `windows\requirements.txt`,
downloads ffmpeg and a pinned, checksum-verified whisper.cpp build, the same speech and VAD
models as the Mac (~1.6 GB, once, into `%USERPROFILE%\.cache\whisper`), puts `callrec` in
`%USERPROFILE%\bin` (for cmd, PowerShell and Git Bash) and on your PATH, creates
`%USERPROFILE%\Calls` with its `CLAUDE.md`, installs the Claude Code skill, and adds the tray app
to the Start menu and to Startup (`CALLREC_NO_LOGIN_ITEM=1` skips Startup). A PC without the
Microsoft Visual C++ runtime gets it too, which is the one step that asks for permission.

Recordings, transcripts, summaries, the index, the 27 languages and every `callrec` command are
the same as on the Mac. What differs:

| On the Mac | On Windows |
|---|---|
| BlackHole driver + *Call Capture* device; output switched during a call | Nothing to install or switch: **WASAPI loopback** records whatever plays on the default output |
| Volume keys dead while recording | Volume keys keep working |
| Menu bar dot | **Tray icon** (same menu; the timer is in its tooltip). Windows 11 may hide it behind `^` — drag it onto the taskbar |
| `callrec fix-audio` restores the output device | Clears stale recorder state and reports the output device (nothing was switched); a recording still running is left alone (`callrec stop` ends it) |
| `callrec status` warns when the output is stuck | Reports `output device → <name> (loopback ok: <device>)`, or `(loopback missing)` and how to fix it |
| Mic permission prompt | *Settings › Privacy & security › Microphone › Let desktop apps access your microphone* must be on; `callrec stop` warns when a track got no sound |
| Notifications | Windows toasts |

The far side is whatever plays on your **default** output. If a call app sends audio to a
different device, set `CALLREC_LOOPBACK_DEV` to part of that device's name. Windows on ARM is
not supported yet (the capture library has no ARM64 build).

## ✨ What you get

| | |
|---|---|
| 🎙️ **Both sides, separately** | Your mic and the call audio are two tracks, so the transcript says who spoke: `Me:` / `Them:` |
| 🔒 **On-device transcription** | [whisper.cpp](https://github.com/ggerganov/whisper.cpp) with Metal. No audio is ever uploaded |
| 📄 **A summary for every call** | **Primary points**, an **action-items** table (owner · task · deadline · agreed?) and **sentiment** — then sections for the kind of call: questions and gaps for an interview, decisions and blockers for a work call, objections and next steps for a sales call |
| 🌍 **27 languages** | Detected automatically for each side. Summary and app in the language you choose |
| 🗂️ **Plain files you own** | One folder per call, an index, and text you can grep |
| 🤖 **Claude Code ready** | "What did we decide with Acme?" reads the index, not every file |

Every summary cites timestamps, flags names and numbers that may have been misheard, and writes
*unassigned*, *vague* or *unclear* rather than guessing. If the model fails, nothing is written:
an absent summary is honest, an invented one is not.

## 🌍 Languages

<p align="center">
English · עברית · हिन्दी · Français · Español · Italiano · العربية · 中文 · 日本語 · 한국어 · Deutsch ·
Português · Русский · Türkçe · Nederlands · Polski · Українська · Tiếng Việt · Bahasa Indonesia ·
ไทย · বাংলা · தமிழ் · Svenska · Ελληνικά · Čeština · Română · Magyar
</p>

| Setting | Where | Default |
|---|---|---|
| **Call language** | *Settings › Call language* | **Automatic** — detected per side |
| **Summary language** | *Settings › Summary language* | English |
| **App language** | *Settings › Interface language* | English |

- Each side is transcribed in the language it was spoken. A Hebrew call can get an English
  summary, or the other way round; quotes keep the original words with a translation.
- Hebrew and Arabic run right to left in both the PDF and the menus.
- Leave *Call language* on **Automatic** unless whisper gets your language wrong. That is the
  case for **Bengali**, which whisper hears as Hindi: set it to বাংলা and any side detected as
  neither English nor Bengali is transcribed again. Tamil and Bengali transcripts have more
  spelling errors than the rest.
- Every one of the 27 is tested with a synthetic voice. The app and PDF translations were
  written and reviewed by AI models, not native speakers — corrections are welcome.

## 🔒 Privacy

| Stays on your Mac | Leaves your Mac |
|---|---|
| All audio | The transcript of a non-personal call, sent to Claude to write the summary |
| Transcription | For a personal call, only a short excerpt, used to classify it |
| The PDF, the index, the gist (local Ollama) | |

- **Personal calls are never summarised** (override per call with `--include-personal`).
- **`CALLREC_NO_ANALYZE=1`** turns automatic summaries off, so nothing leaves your Mac unless you
  run `callrec analyze` yourself.
- **Consent.** Recording laws differ: some places need one party's consent, some need everyone's.
  Tell people you're recording.

## ⚙️ How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/how-it-works-dark.svg">
  <img src="docs/images/how-it-works-light.svg" alt="On your Mac: your mic and the call audio (via BlackHole) go to ffmpeg as two tracks, whisper.cpp transcribes each side, giving transcript.txt. The transcript goes to Claude for the summary, which comes back as analysis.pdf.">
</picture>

macOS can only record inputs, and your speakers are an output. **BlackHole** loops the call
audio back in, and FreeCallRecorder switches your output to the *Call Capture* device
(speakers + BlackHole) when you start and back when you stop. **whisper.cpp** transcribes each
track with voice-activity detection; `merge-tracks.py` stitches them into `Me:` / `Them:` turns,
dropping speaker echo and whisper's silence hallucinations.

## 💻 Command line

The menu bar app is a front end for `callrec`, which does everything scriptably:

```bash
callrec start acme-renewal       # → ~/Calls/2026-11-20_1400-acme-renewal/
callrec start -r offsite         # in-person meeting: mic only
callrec stop                     # stop, transcribe, summarise, index
callrec analyze <dir>            # write the summary for one call (--force to redo it)
callrec pdf <dir>                # (re)print its PDF
callrec settings                 # show the three language settings
callrec settings summary-language he
callrec status                   # recording? is the output device stuck?
callrec fix-audio                # recover after a crash
callrec prune --older-than 90d --audio-only
```

```
~/Calls/2026-11-20_1400-acme-renewal/
  analysis.pdf      the summary, for you
  analysis.md       the same summary as Markdown, for search and agents
  transcript.txt    [00:00:00] Me: …  /  [00:00:06] Them: …
  meta.json         date, duration, languages, call type
  me.m4a them.m4a   the two raw tracks
```

`~/Calls` also carries `INDEX.md` (one line per call) and a `CLAUDE.md` contract, and the repo
ships a Claude Code skill (`skills/calls`), so an agent goes straight to the right file.

<details>
<summary><b>Notes and limits</b></summary>

<br>

- **`Them:` is everyone on the far end.** Separating by track tells you which *side* spoke,
  not which *person*.
- **Wear headphones if you can.** Otherwise your mic hears your speakers. Duplicates are
  detected and dropped, but not hearing them at all is better.
- **Volume keys don't work while recording** (a macOS Multi-Output limitation). Use the menu
  bar's volume items, or set the level before you start.
- **Bluetooth headphones:** create the device with your headphones as the speaker half
  (`callrec-mkmulti "<name>"`), or you'll capture silence.
- **Language is detected once per side,** from its opening. A side that switches language
  mid-call may come out garbled after the switch.
- **Long calls:** the summary reads the first ~24k and last ~12k characters of the transcript.
- **Apple Silicon assumed** (Metal). Intel works, slower.

</details>

<details>
<summary><b>Configuration</b></summary>

<br>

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
<summary><b>Project layout and tests</b></summary>

<br>

```
bin/callrec                    the recorder, one bash script
bin/merge-tracks.py            two track transcripts → one labelled transcript
bin/analyze-call.py            classify a call, write its summary
bin/render-pdf.py              summary → styled PDF
bin/callrec-settings.py        language settings
bin/callrec-strings.json       every interface and PDF string, in 27 languages
bin/clean-gist.py              one clean index line out of a chatty local model
app/CallRecBar.swift           the menu bar app: one file, swiftc, no Xcode
audio/*.swift                  the Call Capture device, output switching, volume
templates/Calls-CLAUDE.md      the contract dropped into ~/Calls
skills/calls/SKILL.md          Claude Code skill
docs/BUILD-PROMPT.md           a spec detailed enough to rebuild it from scratch
tests/run-all.sh               unit, end-to-end (real whisper) and hardware tests
```

The end-to-end tests make speech with macOS `say` in all 27 languages and run real ffmpeg and
whisper.cpp on it, so no live call is needed. No test ever sends a transcript anywhere.

</details>

<div align="center">
<br>
<sub>MIT licensed · Built for people who'd rather keep their calls to themselves</sub>
</div>
