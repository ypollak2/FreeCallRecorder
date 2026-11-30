#!/usr/bin/env python3
"""Reduce a local model's raw stdout to one clean index line. Reads stdin, writes stdout.

Small models are chatty in ways that are not obvious until you see the output land in a
file: reasoning banners, "Sure! Here's a summary:", markdown bullets, wrapping quotes.
The first run of this wrote the literal gist "Thinking...".

Emitting nothing is a valid, correct result. An empty gist is honest; a wrong one is not.
"""

import re
import sys

# Reasoning models bracket their chain of thought with these literal lines.
THINK_OPEN = re.compile(r"^\s*thinking\.{0,3}\s*$", re.I)
THINK_CLOSE = re.compile(r"^\s*\.{0,3}\s*done thinking\.?\s*$", re.I)

# Openers that mean the real answer is still coming. Two shapes, deliberately narrow: a
# short lead-in ending in a colon ("Here's a summary:"), or a bare acknowledgement alone
# on its line.
#
# ponytail: this used to key on the WORDS — `(…|summary|gist)\b[^.]*[:.]?$`. That also
# swallows "Summary rejected by the board", which is a perfectly good gist, and the failure
# is silent: the call just quietly has no summary and you never learn why. Anchor on the
# trailing colon, which is what actually marks a lead-in, not on the vocabulary.
PREAMBLE = re.compile(r"^\s*[^.\n]{0,60}:\s*$")
ACK = re.compile(r"^\s*(sure|certainly|of course|okay|ok)\b[!.]?\s*$", re.I)


# ollama writes terminal control codes (spinner, erase-line) even when its stdout is a
# pipe. Left in, they end up inside the gist — the first fixed version of this produced
# "...during an audio \x1b[K".
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def clean(raw):
    # 0. terminal control codes and spinner carriage returns.
    # ponytail: a bare \r means "overwrite this line" — it is how ollama animates its
    # spinner — so keep only what follows the LAST \r on a line and discard the rest.
    # Turning \r into \n instead (what this did originally) keeps every spinner frame and
    # glues them onto the front of the summary: "spinner Actual summary text."
    # CRLF is a line ending rather than an overwrite, so normalise that first.
    raw = ANSI.sub("", raw).replace("\r\n", "\n")
    raw = re.sub(r"^.*\r", "", raw, flags=re.M)

    # 1. tagged chain of thought
    raw = re.sub(r"<think>.*?</think>", "", raw, flags=re.S | re.I)
    raw = re.sub(r"<think>.*", "", raw, flags=re.S | re.I)  # unterminated

    # 2. banner-delimited chain of thought
    lines, skipping = [], False
    for line in raw.splitlines():
        if THINK_OPEN.match(line):
            skipping = True
            continue
        if THINK_CLOSE.match(line):
            skipping = False
            continue
        if not skipping:
            lines.append(line)

    # 3. the first paragraph that actually says something.
    # ponytail: a PARAGRAPH, not a line. ollama hard-wraps its output, so taking the first
    # line alone truncated a summary mid-sentence at "...during an audio".
    para, started = [], False
    for line in lines:
        stripped = line.strip()
        if not started:
            if not stripped or PREAMBLE.match(stripped) or ACK.match(stripped):
                continue
            started = True
            para.append(stripped)
        elif stripped:
            para.append(stripped)
        else:
            break

    text = " ".join(para)
    text = re.sub(r"^[-*+•]\s*", "", text)   # bullet
    text = re.sub(r"^#+\s*", "", text)       # heading
    text = text.strip().strip('"').strip("'").strip("*").strip()
    text = re.sub(r"\s+", " ", text)
    return text[:160] if len(text) >= 3 else ""


if __name__ == "__main__":
    sys.stdout.write(clean(sys.stdin.read()) + "\n")
