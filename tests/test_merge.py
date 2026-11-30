#!/usr/bin/env python3
"""Unit tests for merge-tracks.py. Synthetic whisper JSON — fast, no audio, no model."""

import difflib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
MERGE = os.path.join(HERE, "..", "bin", "merge-tracks.py")

# import merge-tracks.py directly too, so the scoring helpers can be tested in isolation
_spec = importlib.util.spec_from_file_location("merge_tracks", MERGE)
MT = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(MT)


def wjson(*segs, language="en"):
    """Build a whisper.cpp -oj payload from (start_ms, end_ms, text) tuples."""
    return {
        "result": {"language": language},
        "transcription": [
            {
                "timestamps": {"from": "-", "to": "-"},
                "offsets": {"from": s, "to": e},
                "text": t,
            }
            for s, e, t in segs
        ],
    }


class MergeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def write(self, name, payload):
        p = os.path.join(self.tmp, name)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        return p

    def run_merge(self, *tracks, meta=None, extra=()):
        out = os.path.join(self.tmp, "transcript.txt")
        cmd = [sys.executable, MERGE, "--out", out]
        if meta:
            cmd += ["--meta", meta]
        cmd += [*extra, *tracks]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(out, encoding="utf-8") as f:
            return f.read(), proc.stdout

    # --- Phase 1 core: interleaving and labels -------------------------------
    def test_interleaves_two_tracks_in_time_order(self):
        me = self.write("me.json", wjson((0, 2000, "Hi, thanks for hopping on.")))
        them = self.write("them.json", wjson((2500, 5000, "No problem at all.")))
        text, _ = self.run_merge(f"me={me}", f"them={them}")
        self.assertEqual(
            text.strip().splitlines(),
            [
                "[00:00:00] Me: Hi, thanks for hopping on.",
                "[00:00:02] Them: No problem at all.",
            ],
        )

    def test_timestamps_are_hhmmss_across_an_hour(self):
        me = self.write("me.json", wjson((3_723_000, 3_725_000, "Still here.")))
        text, _ = self.run_merge(f"me={me}")
        self.assertIn("[01:02:03] Me: Still here.", text)

    def test_folds_consecutive_same_speaker_segments(self):
        me = self.write(
            "me.json",
            wjson((0, 2000, "First part."), (2000, 4000, "Second part."), (4000, 6000, "Third.")),
        )
        text, _ = self.run_merge(f"me={me}")
        self.assertEqual(text.strip(), "[00:00:00] Me: First part. Second part. Third.")

    def test_interruption_lands_in_the_right_place(self):
        me = self.write("me.json", wjson((0, 3000, "So the price is"), (6000, 8000, "right, ten.")))
        them = self.write("them.json", wjson((3200, 5800, "Wait, how much?")))
        text, _ = self.run_merge(f"me={me}", f"them={them}")
        self.assertEqual(
            [l.split(": ")[0] for l in text.strip().splitlines()],
            ["[00:00:00] Me", "[00:00:03] Them", "[00:00:06] Me"],
        )

    # --- hallucination / noise filtering ------------------------------------
    def test_drops_blank_audio_and_bracket_markers(self):
        me = self.write(
            "me.json",
            wjson((0, 3000, "[BLANK_AUDIO]"), (3000, 6000, "(silence)"), (6000, 9000, "Real words.")),
        )
        text, _ = self.run_merge(f"me={me}")
        self.assertEqual(text.strip(), "[00:00:06] Me: Real words.")

    def test_drops_punctuation_only_and_sub_200ms_segments(self):
        me = self.write("me.json", wjson((0, 3000, "..."), (3000, 3100, "Yes"), (4000, 7000, "Kept.")))
        text, _ = self.run_merge(f"me={me}")
        self.assertEqual(text.strip(), "[00:00:04] Me: Kept.")

    def test_drops_short_thank_you_hallucination_but_keeps_a_real_one(self):
        me = self.write("me.json", wjson((0, 1000, "Thank you.")))
        text, _ = self.run_merge(f"me={me}")
        self.assertEqual(text.strip(), "")
        me2 = self.write("me2.json", wjson((0, 3000, "Thank you.")))
        text2, _ = self.run_merge(f"me={me2}")
        self.assertIn("Thank you.", text2)

    def test_drops_short_thank_you_hallucinations_in_every_language(self):
        for phrase in ("תודה רבה.", "धन्यवाद।", "Merci.", "Gracias.", "Grazie.", "شكراً."):
            me = self.write("me.json", wjson((0, 1000, phrase)))
            text, _ = self.run_merge(f"me={me}")
            self.assertEqual(text.strip(), "", f"kept hallucinated {phrase!r}")
            me2 = self.write("me2.json", wjson((0, 3000, phrase)))
            text2, _ = self.run_merge(f"me={me2}")
            self.assertIn(phrase, text2, f"dropped a long, real {phrase!r}")

    def test_drops_subtitle_credits_of_any_length(self):
        for credit in ("Sous-titrage ST' 501",
                       "Subtítulos realizados por la comunidad de Amara.org",
                       "Sottotitoli creati dalla comunità Amara.org",
                       "ترجمة نانسي قنقر"):
            me = self.write("me.json", wjson((0, 6000, credit)))
            text, _ = self.run_merge(f"me={me}")
            self.assertEqual(text.strip(), "", f"kept credit {credit!r}")

    def test_speech_that_mentions_subtitles_is_kept(self):
        for line in ("Il faut ajouter des sous-titres à la vidéo.",
                     "Necesitamos subtítulos por idioma.",
                     "Ho visto che amara.org ha i sottotitoli, ma per noi serve altro, "
                     "dobbiamo farli internamente entro la fine del mese prossimo."):
            them = self.write("them.json", wjson((0, 6000, line)))
            text, _ = self.run_merge(f"them={them}")
            self.assertIn(line, text, f"dropped real speech {line!r}")

    def test_character_split_across_segments_is_rejoined(self):
        # whisper.cpp can end a segment halfway through a multi-byte character, leaving the
        # JSON file invalid UTF-8. Seen on Hindi and Bengali; it used to crash the merge.
        word = "বাজেট নিয়ে"                       # Bengali
        b = word.encode("utf-8")
        cut = 4                                   # inside the second character
        assert b[:cut].decode("utf-8", "ignore") != b[:cut].decode("utf-8", "surrogateescape")
        payload = json.dumps(wjson((0, 1500, "@@A@@"), (1500, 3000, "@@B@@"), language="bn"))
        raw = payload.encode("utf-8").replace(b"@@A@@", b[:cut]).replace(b"@@B@@", b[cut:])
        with self.assertRaises(UnicodeDecodeError):
            raw.decode("utf-8")                   # the file really is broken
        p = os.path.join(self.tmp, "them.json")
        with open(p, "wb") as f:
            f.write(raw)
        text, _ = self.run_merge(f"them={p}")
        self.assertIn(word.replace(" ", ""), text.replace(" ", ""))
        self.assertNotIn("\ufffd", text)

    def test_dangling_byte_at_the_end_of_a_track_is_dropped(self):
        payload = json.dumps(wjson((0, 2000, "@@A@@"), language="bn"))
        raw = payload.encode("utf-8").replace(b"@@A@@", "বাজেট".encode("utf-8") + b"\xe0")
        p = os.path.join(self.tmp, "them.json")
        with open(p, "wb") as f:
            f.write(raw)
        text, _ = self.run_merge(f"them={p}")
        self.assertIn("বাজেট", text)
        self.assertNotIn("\ufffd", text)

    def test_non_latin_speech_survives_the_merge_intact(self):
        lines = {"he": "דני, אתה תשלח את הדוח עד יום חמישי?",
                 "hi": "राहुल, क्या तुम गुरुवार तक रिपोर्ट भेज दोगे?",
                 "ar": "أحمد، هل سترسل التقرير قبل يوم الخميس؟"}
        for lang, line in lines.items():
            them = self.write("them.json", wjson((1000, 5000, line)))
            text, _ = self.run_merge(f"them={them}")
            self.assertIn(f"Them: {line}", text, lang)

    # --- speaker bleed ------------------------------------------------------
    def test_drops_mic_echo_of_the_far_side(self):
        # No headphones: the mic hears the speakers, so "them" words show up on "me".
        them = self.write("them.json", wjson((5000, 9000, "Our valuation is forty million.")))
        me = self.write("me.json", wjson((5100, 8900, "our valuation is forty million")))
        text, stdout = self.run_merge(f"me={me}", f"them={them}")
        self.assertEqual(text.strip(), "[00:00:05] Them: Our valuation is forty million.")
        self.assertIn("1 bleed segments dropped", stdout)

    def test_keeps_genuine_simultaneous_speech(self):
        them = self.write("them.json", wjson((5000, 9000, "Our valuation is forty million.")))
        me = self.write("me.json", wjson((5100, 8900, "Sorry, could you repeat that?")))
        text, _ = self.run_merge(f"me={me}", f"them={them}")
        self.assertEqual(len(text.strip().splitlines()), 2)

    # Verbatim from a real capture on 2026-08-14: `say` played through the speakers, so the
    # far side arrived clean on the system track and as a garbled, badly-timed echo on the
    # mic. The original filter (1500ms window, 0.75 char-similarity) missed this entirely and
    # the garbage surfaced as a "Me:" turn.
    REAL_THEM = "This is the far side of the call speaking through system audio."
    REAL_ME = ("Hello, this is the part of the call, speaking through system audio, "
               "and we'll write as held hands per seat.")

    def test_real_world_bleed_is_dropped_despite_garbling_and_time_skew(self):
        them = self.write("them.json", wjson((3460, 6360, self.REAL_THEM)))
        me = self.write("me.json", wjson((1090, 3490, self.REAL_ME)))  # 2.4s off, mangled
        text, stdout = self.run_merge(f"me={me}", f"them={them}")
        self.assertIn("1 bleed segments dropped", stdout)
        self.assertNotIn("Me:", text)
        self.assertIn("Them:", text)

    def test_containment_survives_garbling_that_defeats_character_similarity(self):
        a, b = MT.norm(self.REAL_ME), MT.norm(self.REAL_THEM)
        self.assertGreaterEqual(MT.containment(a, b), MT.BLEED_CONTAINMENT)
        # the pair that character-similarity alone was too weak to catch at the old threshold
        self.assertLess(difflib.SequenceMatcher(None, a, b).ratio(), 0.75)

    def test_one_coincidental_shared_word_is_not_evidence_of_bleed(self):
        # A short genuine reply that happens to echo a single word from the far side.
        # Without a minimum-evidence guard, containment scores this a perfect 1.0 and
        # silently deletes what the user actually said.
        them = self.write("them.json", wjson((5000, 11000,
                          "Let me pull up the pricing document and walk you through it.")))
        me = self.write("me.json", wjson((6000, 6800, "Pricing?")))
        text, stdout = self.run_merge(f"me={me}", f"them={them}")
        self.assertIn("Me: Pricing?", text)
        self.assertIn("0 bleed segments dropped", stdout)

    def test_containment_needs_several_shared_words(self):
        self.assertEqual(MT.containment("pricing", "let me pull the pricing document"), 0.0)
        self.assertEqual(MT.containment("renewal pricing", "renewal pricing"), 0.0,
                         "two shared words is still coincidence territory")
        self.assertGreater(MT.containment("renewal pricing seat twelve",
                                          "renewal pricing seat"), 0.0)

    def test_a_short_genuine_reply_during_far_side_speech_survives(self):
        them = self.write("them.json", wjson((5000, 12000,
                          "So the renewal price is twelve pounds per seat, effective in March.")))
        me = self.write("me.json", wjson((7000, 8200, "That seems steep.")))
        text, _ = self.run_merge(f"me={me}", f"them={them}")
        self.assertIn("Me: That seems steep.", text)

    def test_bleed_filter_can_be_disabled(self):
        them = self.write("them.json", wjson((5000, 9000, "Same exact words here.")))
        me = self.write("me.json", wjson((5100, 8900, "Same exact words here.")))
        text, _ = self.run_merge(f"me={me}", f"them={them}", extra=("--no-bleed-filter",))
        self.assertEqual(len(text.strip().splitlines()), 2)

    def test_identical_text_far_apart_in_time_is_not_bleed(self):
        them = self.write("them.json", wjson((0, 3000, "Yes, that works for me.")))
        me = self.write("me.json", wjson((600_000, 603_000, "Yes, that works for me.")))
        text, _ = self.run_merge(f"me={me}", f"them={them}")
        self.assertEqual(len(text.strip().splitlines()), 2)

    # --- room mode ----------------------------------------------------------
    def test_room_track_gets_a_room_label(self):
        room = self.write("room.json", wjson((0, 3000, "Let's start the standup.")))
        text, _ = self.run_merge(f"room={room}")
        self.assertEqual(text.strip(), "[00:00:00] Room: Let's start the standup.")

    # --- meta stamping ------------------------------------------------------
    def test_stamps_languages_and_counts_into_meta(self):
        meta_path = os.path.join(self.tmp, "meta.json")
        with open(meta_path, "w") as f:
            json.dump({"label": "acme"}, f)
        me = self.write("me.json", wjson((0, 3000, "Shalom."), language="he"))
        them = self.write("them.json", wjson((4000, 7000, "Hello."), language="en"))
        self.run_merge(f"me={me}", f"them={them}", meta=meta_path)
        with open(meta_path) as f:
            meta = json.load(f)
        self.assertEqual(meta["languages"], {"me": "he", "them": "en"})
        self.assertEqual(meta["turns"], 2)
        self.assertEqual(meta["label"], "acme", "must not clobber existing keys")

    def test_missing_track_file_is_a_warning_not_a_crash(self):
        me = self.write("me.json", wjson((0, 3000, "Only one side.")))
        text, _ = self.run_merge(f"me={me}", f"them={self.tmp}/nope.json")
        self.assertIn("Only one side.", text)

    def test_empty_transcription_yields_empty_file_not_an_error(self):
        me = self.write("me.json", wjson())
        text, _ = self.run_merge(f"me={me}")
        self.assertEqual(text, "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
