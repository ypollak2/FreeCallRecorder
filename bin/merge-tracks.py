#!/usr/bin/env python3
"""Merge per-track whisper.cpp JSON into one speaker-labelled transcript.

    merge-tracks.py --out transcript.txt me=me.json them=them.json

Mixing mic and system audio into one mono file would permanently destroy who-said-what.
So the two sides are recorded separately and stitched back together here, using the
millisecond offsets whisper.cpp emits with -oj.

Three things this has to clean up, all of them real:

1. whisper hallucinates on silence. While the far side talks, the mic track is quiet,
   and turbo happily invents "Thank you." / "[BLANK_AUDIO]" / a stray period there.
2. speaker bleed. Unless you wear headphones, your mic also picks up your speakers, so
   the far side's words appear on BOTH tracks. On a text collision we trust `them`:
   the system-audio track is a clean digital feed, the mic track is a room recording
   of it. (Wear headphones and this case disappears entirely.)
3. segment spam. whisper emits a segment every few seconds; a raw dump is unreadable
   and expensive for an LLM to eat. Consecutive segments from one speaker get folded
   into a single labelled paragraph.
"""

import argparse
import codecs
import difflib
import json
import os
import re
import sys

# whisper's non-speech markers, plus the punctuation-only segments it emits on silence.
NOISE_RE = re.compile(
    r"^\s*(\[[^\]]*\]|\([^)]*\)|\*[^*]*\*|[\s.,!?\-–—_…·]*)\s*$"
)
# Phrases turbo reliably hallucinates over silence and background hiss.
HALLUCINATION_PHRASES = {
    "thank you.", "thanks for watching!", "thank you for watching.",
    "you", "bye.", "okay.", "so", ".", "please subscribe.",
    "subtitles by the amara.org community", "transcription by castingwords",
    # The same reflex in the other languages callrec transcribes. Only dropped when short,
    # like the English ones, so a real "merci" that runs on survives. Known cost, as in
    # English: a real sub-2s "Gracias." at the end of a call is dropped too.
    "תודה.", "תודה רבה.", "תודה רבה!", "תודה שצפיתם!",                  # he
    "धन्यवाद।", "धन्यवाद.", "धन्यवाद",                                       # hi
    "merci.", "merci !", "merci d'avoir regardé !", "merci d'avoir regardé.",  # fr
    "gracias.", "¡gracias!", "¡gracias por ver!", "gracias por ver el video.",  # es
    "grazie.", "grazie a tutti.", "grazie per la visione!",                  # it
    "شكرا.", "شكراً.", "شكرا لكم.", "شكرا للمشاهدة.",                      # ar
}
# Subtitle credits from whisper's training data. turbo emits them over long silences, so they
# are dropped whatever their duration -- but only as whole credit phrases in a short segment.
# A bare "sous-titr" would also have eaten "il faut ajouter des sous-titres à la vidéo", and a
# 30 s segment that mentions subtitles once is speech, not a credit.
CREDITS_RE = re.compile(
    r"amara\.org|castingwords|sous-titrage st'? ?\d+|sous-titres réalisés par"
    r"|subtítulos realizados por|sottotitoli creati dal|نانسي قنقر|اشتركوا في القناة",
    re.I,
)
CREDITS_MAX_CHARS = 80

MIN_MS = 200          # a segment shorter than this carries no real speech
# ponytail: both of these were tuned on synthetic data and were far too strict for real
# bleed. Measured on an actual capture: the far side's words landed on the mic track with
# whisper placing them 2.4s off (VAD latches onto room noise before the speech) and the text
# came out as "...and we'll write as held hands per seat" against a true "...renewal price is
# twelve pounds per seat". Tight overlap + character similarity misses that completely.
BLEED_OVERLAP_MS = 4000   # how close two segments must be to count as the same moment
BLEED_SIMILARITY = 0.62   # difflib ratio above which we call it the same words
BLEED_CONTAINMENT = 0.55  # share of the shorter segment's words present in the other
MIN_SHARED_WORDS = 3      # below this, word overlap is coincidence, not evidence
MIN_ECHO_CHARS = 20       # below this, one string sitting inside another proves nothing


def load_whisper_json(path):
    """whisper.cpp's JSON, with segment texts repaired into valid UTF-8.

    ponytail: whisper.cpp cuts segments on token boundaries, and a token can end halfway
    through a multi-byte character. Seen on Hindi and Bengali: the JSON file is then not
    valid UTF-8 at all, and a strict read crashed the merge -- the whole call got no
    transcript. Read the bytes losslessly (surrogateescape), then decode the segments IN
    ORDER through one incremental decoder, so a character split across two segments is
    joined back together. Anything still broken becomes U+FFFD instead of a crash.
    """
    with open(path, "rb") as f:
        data = json.loads(f.read().decode("utf-8", "surrogateescape"))
    dec = codecs.getincrementaldecoder("utf-8")(errors="replace")
    segs = data.get("transcription") or []
    for i, seg in enumerate(segs):
        raw = (seg.get("text") or "").encode("utf-8", "surrogateescape")
        last = i == len(segs) - 1
        seg["text"] = dec.decode(raw, final=last)
        if last:
            # whisper sometimes stops mid-character at the very end of a track; that byte
            # cannot be completed, and a trailing "\ufffd" reads worse than nothing
            seg["text"] = seg["text"].rstrip("\ufffd")
    return data


def parse_segments(path, speaker):
    data = load_whisper_json(path)
    lang = (data.get("result") or {}).get("language")
    out = []
    for seg in data.get("transcription") or []:
        text = (seg.get("text") or "").strip()
        off = seg.get("offsets") or {}
        start, end = off.get("from"), off.get("to")
        if start is None or end is None:
            continue
        if not text or NOISE_RE.match(text):
            continue
        if end - start < MIN_MS:
            continue
        if text.lower().strip() in HALLUCINATION_PHRASES and end - start < 2000:
            continue
        if len(text) <= CREDITS_MAX_CHARS and CREDITS_RE.search(text):
            continue
        out.append({"speaker": speaker, "start": start, "end": end, "text": text})
    return out, lang


def norm(text):
    return re.sub(r"[^\w\s]", "", text.lower()).strip()


# Words too common to be evidence that two segments are the same utterance.
STOPWORDS = {
    "the", "a", "an", "is", "was", "are", "were", "this", "that", "it", "of", "to", "and",
    "in", "on", "for", "i", "you", "we", "they", "he", "she", "so", "but", "or", "our",
    "your", "my", "at", "as", "be", "not", "do", "does", "did", "have", "has", "had",
}


def content_words(text):
    return {w for w in norm(text).split() if w not in STOPWORDS and len(w) > 2}


def containment(a, b):
    """Share of the shorter segment's content words that appear in the other.

    ponytail: character-level similarity collapses when whisper garbles the quiet copy —
    "renewal price is twelve pounds" vs "we'll write as held hands" scores near nothing even
    though "speaking through system audio" is word-for-word identical. Comparing sets of
    content words survives the garbling, and normalising by the SHORTER segment survives the
    two sides being transcribed at very different lengths.
    """
    wa, wb = content_words(a), content_words(b)
    shared = wa & wb
    # ponytail: a set of one or two words hits 1.0 on a single coincidence — "Pricing." said
    # over "let me check the pricing document" would score a perfect match and delete a
    # genuine reply. Demand real evidence before this metric is allowed to drop anything.
    if len(shared) < MIN_SHARED_WORDS or min(len(wa), len(wb)) < MIN_SHARED_WORDS:
        return 0.0
    return len(shared) / min(len(wa), len(wb))


def drop_bleed(segments, trusted="them", bleeder="me"):
    """Remove `bleeder` segments that are just an echo of a `trusted` segment."""
    trusted_segs = [s for s in segments if s["speaker"] == trusted]
    if not trusted_segs:
        return segments, 0
    kept, dropped = [], 0
    for s in segments:
        if s["speaker"] != bleeder:
            kept.append(s)
            continue
        a = norm(s["text"])
        echo = False
        for t in trusted_segs:
            if t["start"] - BLEED_OVERLAP_MS > s["end"] or s["start"] - BLEED_OVERLAP_MS > t["end"]:
                continue
            b = norm(t["text"])
            if not a or not b:
                continue
            # ponytail: plain substring containment is only evidence when the shorter side
            # is substantial. "Pricing?" is a substring of "let me pull up the pricing
            # document" — treating that as an echo deletes what the user actually said.
            substring_echo = (a in b or b in a) and min(len(a), len(b)) >= MIN_ECHO_CHARS
            if (substring_echo
                    or containment(a, b) >= BLEED_CONTAINMENT
                    or difflib.SequenceMatcher(None, a, b).ratio() >= BLEED_SIMILARITY):
                echo = True
                break
        if echo:
            dropped += 1
        else:
            kept.append(s)
    return kept, dropped


def fold(segments):
    """Collapse consecutive same-speaker segments into one turn."""
    turns = []
    for s in segments:
        if turns and turns[-1]["speaker"] == s["speaker"]:
            turns[-1]["text"] += " " + s["text"]
            turns[-1]["end"] = s["end"]
        else:
            turns.append(dict(s))
    return turns


def hhmmss(ms):
    total = ms // 1000
    return f"{total // 3600:02d}:{(total % 3600) // 60:02d}:{total % 60:02d}"


LABELS = {"me": "Me", "them": "Them", "room": "Room"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("tracks", nargs="+", metavar="speaker=file.json")
    ap.add_argument("--out", required=True)
    ap.add_argument("--meta", help="meta.json to stamp with detected languages")
    ap.add_argument("--no-bleed-filter", action="store_true")
    args = ap.parse_args()

    segments, langs = [], {}
    for spec in args.tracks:
        speaker, _, path = spec.partition("=")
        if not path:
            sys.exit(f"expected speaker=file.json, got: {spec}")
        if not os.path.exists(path):
            print(f"warning: missing {path}, skipping {speaker}", file=sys.stderr)
            continue
        segs, lang = parse_segments(path, speaker)
        segments += segs
        if lang:
            langs[speaker] = lang

    dropped = 0
    if not args.no_bleed_filter:
        segments, dropped = drop_bleed(segments)

    # ponytail: sort by start time, tie-broken by end, so an interruption lands in the
    # right place instead of depending on which file we happened to read first.
    segments.sort(key=lambda s: (s["start"], s["end"]))
    turns = fold(segments)

    lines = []
    for t in turns:
        label = LABELS.get(t["speaker"], t["speaker"].capitalize())
        lines.append(f"[{hhmmss(t['start'])}] {label}: {t['text']}")
    body = "\n".join(lines) + ("\n" if lines else "")

    tmp = args.out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(body)
    os.replace(tmp, args.out)

    if args.meta and os.path.exists(args.meta):
        with open(args.meta, encoding="utf-8") as f:
            meta = json.load(f)
        meta["languages"] = langs
        meta["turns"] = len(turns)
        meta["bleed_segments_dropped"] = dropped
        tmp = args.meta + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, args.meta)

    langs_str = ", ".join(f"{k}={v}" for k, v in sorted(langs.items())) or "unknown"
    print(f"{len(turns)} turns, {dropped} bleed segments dropped, languages: {langs_str}")


if __name__ == "__main__":
    main()
