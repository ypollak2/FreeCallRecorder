#!/usr/bin/env python3
"""Classify a call transcript and analyse it for whatever that kind of call is for.

    analyze-call.py <call-dir> [--timeout 180] [--force] [--include-personal] [--lang English]

Writes `analysis.md` into the call folder and stamps `call_type` into `meta.json`.
Every analysis opens with primary points, action items and sentiment, then the sections
that call type deserves. It is written in English (or --lang / $CALLREC_ANALYSIS_LANG)
whatever language the call was in, quoting the original words with a translation.

Why classify first: an interview and a standup want completely different questions asked
of them. "What were the action items" is the wrong thing to extract from an interview, and
"which competencies went unprobed" is meaningless for a catch-up with a friend. One generic
"summarise this" prompt produces something bland enough to be useless for all of them.

ponytail: this is the first thing in callrec that sends call content off the machine, and
that is a deliberate departure from the rest of the design. Everything else here is offline
on purpose. Two consequences that are not optional:

  - PERSONAL calls are classified but NOT analysed, and their text is never sent anywhere
    beyond the classification excerpt. A private conversation with a friend is the case
    where uploading is least defensible and least useful.
  - Every failure path writes nothing rather than a guess, exactly like the gist. An absent
    analysis is honest; an invented one about a real conversation with a real person is not.
"""

import argparse
import json
import os
import re
import subprocess
import sys

# How much transcript to send. Long calls are truncated rather than refused — the opening
# and closing of a call carry most of the decisions, so take from both ends rather than
# just the head, which would miss every conclusion.
HEAD_CHARS = 24000
TAIL_CHARS = 12000

# Below this a transcript is a test recording or a mis-click (~70 words).
MIN_CHARS = 400

TYPES = ("INTERVIEW", "WORK", "SALES", "PERSONAL", "OTHER")

# Every analysed call opens with the same three sections, whatever its type: the user reads
# analysis.md for "what mattered, who owes what, how did it go" first, and only then for the
# questions specific to an interview or a sales call. Keeping them common also means an agent
# can find action items in any analysis.md at the same heading.
COMMON_SECTIONS = """## Primary points
The three to seven most important things discussed or concluded, most important first, as
bullets with timestamps.

## Action items
A table: owner, task, deadline, agreed?. Only list an owner if the transcript actually names
one -- write "unassigned" rather than guessing. "Agreed?" is whether the owner audibly
accepted it. Mark vague intent ("we'll look into it") as vague rather than as a firm
commitment.

## Sentiment
- **Overall:** positive / neutral / negative / mixed, and one sentence on why.
- **Me:** tone and engagement, with one short quote as evidence.
- **Them:** the same for the far side.
- **Shifts:** moments where the tone clearly changed, with timestamps and what triggered it.
A transcript carries words, not tone of voice. Judge from what was said, and write "unclear
from the transcript" rather than inventing a mood the words do not show."""

REQUIRED_HEADINGS = ("Primary points", "Action items", "Sentiment")

# What else is worth extracting differs per call type. Keep these concrete: an instruction to
# "summarise" produces prose nobody re-reads, while an instruction to list owners and
# deadlines produces something you can act on.
PROMPTS = {
    "INTERVIEW": """This is a job interview. After the common sections, add:

## Verdict
Two sentences: how it went, and the single thing that most helped or hurt.

## Questions asked
Each question put to the candidate, and how substantively it was answered
(concrete example given / general claim only / deflected).

## Competencies covered
Which skill areas were actually probed -- and, importantly, which obvious ones were NOT.

## Answer quality
Where answers were specific and evidenced, and where they were vague or hedged. Quote
briefly with timestamps.

## Follow-ups
What should be asked next time, or checked on a reference call.""",

    "WORK": """This is a work call. After the common sections, add:

## Decisions
Each decision reached. Mark anything that was discussed but explicitly left open.

## Blockers
Dependencies or obstacles raised, and whether each got a resolution.

## Disagreements
Anything contested: the topic, and whether it was settled or deferred.

## Loose ends
Raised and never returned to.""",

    "SALES": """This is a sales or client call. After the common sections, add:

## Where it stands
Two sentences on the state of the deal or relationship after this call.

## Objections
Each concern raised, the response given, and whether it was actually resolved.

## Signals
Buying or churn signals in what they said -- quote briefly with timestamps.

## Next steps
What was agreed, and what should happen that was not agreed.""",

    "OTHER": """After the common sections, add:

## What this was
Two sentences on the purpose and outcome of the call.

## Open questions
Raised and not resolved.""",
}

CLASSIFY_PROMPT = """Classify this call transcript as exactly one of:

INTERVIEW - a job interview, in either direction
WORK      - an internal work call: standup, planning, 1:1, project discussion
SALES     - a sales, client, supplier, or partnership call
PERSONAL  - a personal or social call with friends or family, no business purpose
OTHER     - anything else: a lecture, an appointment, a recorded video

The transcript may be in any language. Reply with the single English word and nothing else."""

ANALYSIS_HEADER = """You are analysing a machine transcript of a real conversation.

Write the whole analysis in {lang}, whatever language the call was in. The transcript may be
in any language, or switch between several. When you quote, give the original words followed
by a {lang} translation in brackets -- the original is what can be searched for in the
transcript.

Rules that matter more than thoroughness:
- `Me:` is the person who recorded this. `Them:` is EVERYONE on the far end under one
  label — it does not distinguish between people. Never attribute a quote to a named
  individual unless the transcript itself makes it unambiguous.
- Names, numbers and currency are routinely misheard by the transcriber. Quote them as
  written but flag them as transcript-derived rather than stating them as fact.
- If a section has nothing in it, write "None." Do not pad, and do not infer content that
  is not there. An empty section is a finding.
- Cite timestamps like [00:12:40] so the reader can jump to the moment.

Use exactly these headings, in this order, and keep them in English even when the text is in
another language -- the PDF translates them. Everything else goes in {lang}, including table
column names and bullet labels such as "Overall" or "Shifts". `Me` and `Them` stay as they are:
they are the transcript's track labels. Begin with the common sections:
"""


def excerpt(text):
    """Head plus tail, so a long call keeps its conclusions."""
    if len(text) <= HEAD_CHARS + TAIL_CHARS:
        return text
    return (text[:HEAD_CHARS]
            + "\n\n[... middle of the call omitted for length ...]\n\n"
            + text[-TAIL_CHARS:])


def build_prompt(kind, lang, languages):
    """The analysis prompt: accuracy rules, then common sections, then the type's own."""
    head = ANALYSIS_HEADER.replace("{lang}", lang)
    if languages:
        # whisper's own per-track detection, so the model is not left guessing the script
        head += ("\n(Background only, do not repeat it: whisper detected these languages "
                 "per track: " + ", ".join(f"{k}={v}" for k, v in sorted(languages.items()))
                 + ".)\n")
    return (head + "\nYour reply starts with the first heading, with nothing before it.\n\n"
            + COMMON_SECTIONS + "\n\n"
            + PROMPTS.get(kind, PROMPTS["OTHER"]))


def read_meta(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}


def claude_argv():
    """The command that runs Claude Code: $CALLREC_CLAUDE_CMD (a JSON list), else `claude`.

    ponytail: on Windows `claude` is often an npm `.cmd` shim, which subprocess cannot run
    without cmd.exe -- and cmd.exe mangles a multi-line prompt. The Windows CLI resolves the
    real program (claude.exe, or node + cli.js) and hands it over here. Read at call time;
    unset or malformed means plain `claude`, exactly as before.
    """
    try:
        cmd = json.loads(os.environ.get("CALLREC_CLAUDE_CMD") or "null")
    except ValueError:
        cmd = None
    if isinstance(cmd, list) and cmd and all(isinstance(c, str) and c for c in cmd):
        return cmd
    return ["claude"]


def run_claude(prompt, stdin_text, timeout):
    """One `claude -p` call. Returns stdout, or None on any failure at all.

    ponytail: None means "we got nothing", and every caller treats that as "write no
    analysis". There is deliberately no path here that returns partial or invented output.
    """
    try:
        p = subprocess.run(
            claude_argv() + ["-p", prompt],
            input=stdin_text, capture_output=True, text=True, timeout=timeout,
        )
    except FileNotFoundError:
        print("claude CLI not found — skipping analysis", file=sys.stderr)
        return None
    except subprocess.TimeoutExpired:
        print(f"claude timed out after {timeout}s — skipping analysis", file=sys.stderr)
        return None
    if p.returncode != 0:
        print(f"claude exited {p.returncode} — skipping analysis", file=sys.stderr)
        if p.stderr.strip():
            print(p.stderr.strip()[:400], file=sys.stderr)
        return None
    out = p.stdout.strip()
    return out or None


def classify(transcript, timeout):
    # Classification needs far less text than analysis, and sending less of a private call
    # to make this decision is the whole point of doing it as a separate step.
    out = run_claude(CLASSIFY_PROMPT, transcript[:4000], timeout)
    if not out:
        return None
    # Models sometimes wrap the answer in a sentence however firmly you ask. Take the first
    # known label that appears rather than trusting the whole string to be the word.
    found = re.findall(r"\b(" + "|".join(TYPES) + r")\b", out.upper())
    return found[0] if found else None


def meta_set(path, **pairs):
    meta = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                meta = json.load(f)
        except (json.JSONDecodeError, OSError):
            meta = {}
    meta.update(pairs)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("calldir")
    ap.add_argument("--timeout", type=int, default=180)
    ap.add_argument("--force", action="store_true",
                    help="re-analyse even if analysis.md already exists")
    ap.add_argument("--include-personal", action="store_true",
                    help="also analyse calls classified PERSONAL (off by default)")
    ap.add_argument("--lang", default=os.environ.get("CALLREC_ANALYSIS_LANG") or "English",
                    help="language to write analysis.md in (default English, or "
                         "$CALLREC_ANALYSIS_LANG)")
    args = ap.parse_args()

    d = args.calldir
    tpath = os.path.join(d, "transcript.txt")
    mpath = os.path.join(d, "meta.json")
    apath = os.path.join(d, "analysis.md")

    if not os.path.isdir(d):
        sys.exit(f"not a call directory: {d}")
    if not os.path.exists(tpath) or os.path.getsize(tpath) == 0:
        print("no transcript to analyse", file=sys.stderr)
        return 0
    if os.path.exists(apath) and not args.force:
        print(f"analysis.md already exists (use --force to redo): {apath}",
              file=sys.stderr)
        return 0

    with open(tpath, encoding="utf-8") as f:
        transcript = f.read()

    # A transcript of a handful of turns has nothing to analyse and is usually a test
    # recording or a mis-click that produced a few seconds of noise.
    # Measured in characters, not lines: merge-tracks folds a speaker's consecutive segments
    # into one paragraph, so a 67-minute call came out as 3 lines and was skipped. That was 5 of
    # the 28 calls in the 2026-11-30 backfill. The junk recordings there were all under 160 chars.
    if len(transcript.strip()) < MIN_CHARS:
        print("transcript too short to analyse", file=sys.stderr)
        return 0

    kind = classify(transcript, args.timeout)
    if not kind:
        print("could not classify — leaving no analysis", file=sys.stderr)
        return 0
    print(f"classified as {kind}", file=sys.stderr)
    meta_set(mpath, call_type=kind)

    if kind == "PERSONAL" and not args.include_personal:
        print("personal call — classified but not analysed "
              "(override with --include-personal)", file=sys.stderr)
        meta_set(mpath, analyzed=False)
        return 0

    languages = read_meta(mpath).get("languages") or {}
    body = run_claude(build_prompt(kind, args.lang, languages),
                      excerpt(transcript), args.timeout)
    if not body:
        meta_set(mpath, analyzed=False)
        return 0
    # Models still sometimes open with a line of preamble or echo the prompt's background
    # (seen on the first real run: the detected-languages note came back above the first
    # heading). Everything before the first heading line, of any level, is not analysis.
    first = re.search(r"(?m)^#{1,6} ", body)
    if first and first.start() > 0:
        body = body[first.start():]
    # The three common sections are the point of the document. A reply without them is a
    # refusal or a malformed answer, and writing it would be a partial analysis.
    missing = [h for h in REQUIRED_HEADINGS
               if not re.search(r"(?mi)^#{1,6}\s*" + re.escape(h) + r"\s*$", body)]
    if missing:
        print(f"analysis lacks {', '.join(missing)} — leaving no analysis", file=sys.stderr)
        meta_set(mpath, analyzed=False)
        return 0

    label = os.path.basename(os.path.abspath(d))
    lang_line = ("**Language:** "
                 + ", ".join(f"{k}={v}" for k, v in sorted(languages.items())) + "  \n"
                 if languages else "")
    header = (f"# {label}\n\n"
              f"**Call type:** {kind}  \n"
              + lang_line +
              f"*Generated by Claude from `transcript.txt`. A machine reading of a machine "
              f"transcript — verify anything that matters against the source.*\n\n---\n\n")
    tmp = apath + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(header + body + "\n")
    os.replace(tmp, apath)
    meta_set(mpath, analyzed=True, analysis_language=args.lang)
    print(f"analysis → {apath}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
