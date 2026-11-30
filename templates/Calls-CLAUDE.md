# ~/Calls — recorded calls and meetings

Local recordings made by FreeCallRecorder (`callrec`). No audio is ever sent to a cloud
service; the only exception is the transcript of a non-personal call, which goes to Claude
to write the summary. Treat it all as sensitive: these are recordings of other people.

## How to find something (do it in this order)

1. **Read `INDEX.md` first.** One line per call: date, duration, label, mode, and a
   one-line gist. This is the cheap way in — it is a few KB, the transcripts are not.
2. **Then read only the `transcript.txt` you need**, at the path the index links to.
3. **Never read `*.m4a`, `*.json` or `*.pdf`.** `analysis.pdf` is the same summary as
   `analysis.md`, laid out for a person; read the Markdown. The audio is binary and the per-track JSON is just
   the raw whisper output that `transcript.txt` was built from — reading it wastes context
   and tells you nothing extra.

`grep -ril "<term>" ~/Calls --include=transcript.txt` is the right tool when the index
gist is too vague to pick a call.

## Layout

```
~/Calls/
  INDEX.md                              ← start here
  CLAUDE.md                             ← this file
  2026-08-14_1430-acme-diligence/
    transcript.txt                      ← the source of truth
    analysis.md                         ← the summary, when one exists
    analysis.pdf                        ← the same summary as a PDF, for the user
    meta.json                           ← label, mode, duration, languages, call_type
    me.m4a  them.m4a                    ← raw audio (may be pruned after 90 days)
    me.json them.json                   ← raw whisper output
```

## analysis.md

Calls are classified (`INTERVIEW` / `WORK` / `SALES` / `PERSONAL` / `OTHER`, in
`meta.json.call_type`) and analysed with questions suited to that type — competency
coverage for an interview, objections for a sales call. Every analysis opens with the same
three headings: `## Primary points`, `## Action items` (owner / task / deadline / agreed?)
and `## Sentiment`. It is written in English even when the call was not; quotes keep the
original words, so grep `transcript.txt` with the original, not the translation.

Read it as a **shortcut, not a source**. It is a machine reading of a machine transcript,
so it inherits every error in the transcript and adds its own. When the answer matters —
who committed to what, what a number was — quote `transcript.txt` with its timestamp, not
`analysis.md`. If the two disagree, the transcript wins.

**Personal calls are classified but deliberately not analysed**, so a missing `analysis.md`
on a `PERSONAL` call is correct behaviour and not a failure. A missing one elsewhere just
means the analysis step did not run or did not succeed — an absent analysis is never an
error worth reporting.

Folder names are `YYYY-MM-DD_HHMM-<label>`. The date in the folder name is when the
recording **started**, in local time.

## Transcript format

```
[00:00:00] Me: Hi Sarah, thanks for hopping on.
[00:00:06] Them: No problem at all. Our valuation is forty million.
[00:04:12] Me: Let me come back to you on that by Friday.
```

- `Me:` — the microphone track. The user.
- `Them:` — the system-audio track. Everyone on the far end of the call, **all of them
  under one label**. A four-person Zoom is still just `Them:`.
- `Room:` — an in-person meeting recorded with the mic only (`mode: "room"`). Everyone
  present is under this one label, including the user.
- Timestamps are `[HH:MM:SS]` from the start of the recording, VAD-aligned.

## What these transcripts are and are not

Be careful about over-reading them. They are machine transcripts of real conversations:

- **Speaker labels are track-based, not voice-based.** `Them:` never distinguishes between
  two people on the same call. Do not attribute a quote to a named person unless the
  transcript itself makes it unambiguous (e.g. someone says "Sarah, what do you think?").
- **Words are sometimes wrong.** Names, numbers, and currency are the usual casualties
  ("forty million" vs "$40 million"). If a figure matters, say that it came from a
  transcript and may be misheard rather than stating it as fact.
- **Language is auto-detected per track** (English, Hebrew, Hindi, French, Spanish,
  Italian, Arabic are tested), so a bilingual call can have one side in each.
  `meta.json.languages` records what was detected. Detection happens once per track, from
  its opening, so a side that switches language mid-call may come out garbled after the switch.
- **A gap in the transcript is silence or a filter, not necessarily a gap in the call.**
- **The gist in `INDEX.md` is written by a small local model.** It is a search aid, not a
  source. Confirm anything important against the transcript itself.

## Privacy

Do not copy transcript content into anything that leaves this machine — a commit message,
a PR, a shared artifact, a web request — without the user explicitly asking for that
specific thing. Recordings of other people are the most sensitive data in this account.
