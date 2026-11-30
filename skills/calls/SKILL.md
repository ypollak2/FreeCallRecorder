---
name: calls
description: Search, summarise, or pull decisions and action items out of the user's locally recorded calls and meetings in ~/Calls. Use whenever the user refers to something that happened on a call, a meeting, or a conversation — "what did we decide with Acme", "action items from my call yesterday", "did I promise anyone a deadline", "when did I last speak to Sarah", "summarise this week's calls". Also use when they ask what calls exist or whether something was recorded.
---

# Reading the user's recorded calls

Calls are recorded locally by `callrec` and transcribed offline with whisper.cpp. They live
in `~/Calls`. Nothing there has been near a cloud service — keep it that way.

## Procedure

1. **Read `~/Calls/INDEX.md`.** One line per call: date, duration, label, mode, one-line
   gist, and a link to the transcript. Always start here — it is a few KB, while the
   transcripts together can be hundreds of thousands of tokens.

2. **Pick the calls that match** by date, label, or gist. If the request is vague ("the
   pricing conversation"), grep instead of guessing:

   ```bash
   grep -ril "pricing" ~/Calls --include=transcript.txt | tail -20
   ```

   `grep -i -C3` is good for pulling the surrounding turns without reading the whole file.

3. **Read only the matching `transcript.txt` files.** Never read `*.m4a` (binary audio), `analysis.pdf` (a copy of `analysis.md` for people), or
   `me.json`/`them.json` (raw whisper output already folded into the transcript).

   If the call has an `analysis.md`, it is a fast way in — the call is classified
   (`INTERVIEW` / `WORK` / `SALES` / `PERSONAL` / `OTHER`) and every analysis opens with
   `## Primary points`, `## Action items` and `## Sentiment`, then type-specific sections
   (decisions, objections, competencies). Calls may be in Hebrew, Hindi, French, Spanish,
   Italian or Arabic; `analysis.md` is in English, but search `transcript.txt` in the call's
   own language (`meta.json.languages`). Treat it as a **shortcut, not a source**: it is a
   machine reading of a machine transcript. Quote `transcript.txt` for anything that
   matters, and if the two disagree the transcript wins. Personal calls are deliberately
   never analysed, so a missing `analysis.md` there is correct, not a gap.

4. **Answer with timestamps and the call it came from**, so the user can jump to the
   moment: "in `2026-08-14_1430-acme-diligence` at `[00:12:40]` you said you'd send the
   model by Friday."

## Transcript format

```
[00:04:12] Me: Let me come back to you on that by Friday.
```

- `Me:` = the user's microphone. `Them:` = everyone on the far end, collapsed into one
  label. `Room:` = an in-person meeting, everyone present including the user.
- Timestamps are `[HH:MM:SS]` from the start of the recording.

## Accuracy rules — these matter

- **Never attribute a quote to a named individual** just because they were on the call.
  `Them:` does not distinguish between people. Only name someone if the transcript makes it
  unambiguous.
- **Flag numbers, names, and currency as transcript-derived.** Whisper mishears them
  routinely. "The transcript says $40M" — not "the valuation is $40M".
- **The gist in INDEX.md was written by a small local model.** Treat it as a search hint,
  never as a source. Verify against the transcript before repeating it.
- **If you cannot find a call, say so.** Do not reconstruct a plausible-sounding meeting.
  It is very likely the recording simply was not made.

## Useful commands

| Need | Command |
|---|---|
| Rebuild the index | `callrec index` |
| Re-transcribe a call | `callrec transcribe ~/Calls/<folder>` |
| Regenerate a gist | `callrec gist ~/Calls/<folder>` |
| Was something recorded? | `callrec status` |
| Reclaim disk | `callrec prune --older-than 90d --audio-only` |

## Privacy

Do not copy transcript content anywhere it leaves this machine — commits, PRs, published
artifacts, web requests — unless the user explicitly asks for that specific thing. These are
recordings of other people who did not agree to have their words syndicated.
