#!/usr/bin/env python3
"""Unit tests for clean-gist.py — turning a chatty local model into one index line."""

import importlib.util
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location(
    "clean_gist", os.path.join(HERE, "..", "bin", "clean-gist.py")
)
clean_gist = importlib.util.module_from_spec(spec)
spec.loader.exec_module(clean_gist)
clean = clean_gist.clean


class CleanGistTest(unittest.TestCase):
    def test_plain_answer_passes_through(self):
        self.assertEqual(clean("Acme diligence call; agreed to send the model Friday."),
                         "Acme diligence call; agreed to send the model Friday.")

    # --- the bug that shipped a gist reading "Thinking..." -------------------
    def test_strips_banner_delimited_chain_of_thought(self):
        raw = (
            "Thinking...\n"
            "The user wants a one line summary. Let me identify the topic.\n"
            "...done thinking.\n"
            "\n"
            "Quarterly numbers discussed; reported as strong.\n"
        )
        self.assertEqual(clean(raw), "Quarterly numbers discussed; reported as strong.")

    def test_bare_thinking_banner_yields_empty_not_the_banner(self):
        self.assertEqual(clean("Thinking...\n"), "")

    def test_strips_tagged_chain_of_thought(self):
        raw = "<think>weighing what matters here</think>\nPricing agreed at ten per seat."
        self.assertEqual(clean(raw), "Pricing agreed at ten per seat.")

    def test_strips_unterminated_think_tag(self):
        self.assertEqual(clean("<think>cut off mid thought"), "")

    # --- ordinary small-model chattiness ------------------------------------
    def test_strips_preamble_line(self):
        raw = "Sure! Here's a one-line summary:\n\nBudget review; headcount frozen until Q3."
        self.assertEqual(clean(raw), "Budget review; headcount frozen until Q3.")

    def test_strips_bullet_and_heading_markers(self):
        self.assertEqual(clean("- Standup: recorder shipping this week."),
                         "Standup: recorder shipping this week.")
        self.assertEqual(clean("## Vendor call about renewal terms."),
                         "Vendor call about renewal terms.")

    def test_strips_wrapping_quotes_and_bold(self):
        self.assertEqual(clean('"Intro call with the new CFO."'), "Intro call with the new CFO.")
        self.assertEqual(clean("**Intro call with the new CFO.**"), "Intro call with the new CFO.")

    def test_collapses_internal_whitespace(self):
        self.assertEqual(clean("Call   about\tpricing."), "Call about pricing.")

    def test_truncates_to_160_chars(self):
        self.assertEqual(len(clean("x" * 400)), 160)

    # --- terminal noise and wrapping (both shipped into a real gist) --------
    def test_strips_ansi_escape_codes(self):
        raw = "The caller confirms strong quarterly performance.\x1b[K\n"
        self.assertEqual(clean(raw), "The caller confirms strong quarterly performance.")

    def test_strips_ansi_colour_and_spinner_carriage_returns(self):
        raw = "\x1b[?25l\r\x1b[2K\x1b[32m\x1b[0mBudget call; hiring frozen.\x1b[?25h\n"
        self.assertEqual(clean(raw), "Budget call; hiring frozen.")

    def test_rejoins_a_hard_wrapped_sentence(self):
        raw = ("The caller confirms strong quarterly financial performance during an\n"
               "audio test of the recorder.\n")
        self.assertEqual(
            clean(raw),
            "The caller confirms strong quarterly financial performance during an "
            "audio test of the recorder.",
        )

    def test_stops_at_the_paragraph_break(self):
        raw = "Acme renewal agreed at ten per seat.\n\nLet me know if you want more detail!\n"
        self.assertEqual(clean(raw), "Acme renewal agreed at ten per seat.")

    # --- empty is a valid answer; a guess is not ----------------------------
    def test_empty_input_yields_empty(self):
        self.assertEqual(clean(""), "")
        self.assertEqual(clean("\n\n   \n"), "")

    def test_too_short_to_be_meaningful_yields_empty(self):
        self.assertEqual(clean("ok"), "")

    def test_only_preamble_yields_empty_rather_than_the_preamble(self):
        self.assertEqual(clean("Certainly!\nHere is the summary:\n"), "")

    # --- regressions: two silent ways this used to eat a real gist ----------
    def test_gist_may_begin_with_the_word_summary(self):
        # The preamble filter used to key on the WORDS, so any line starting "Summary…"
        # was discarded as a lead-in and the call silently ended up with no gist at all.
        self.assertEqual(clean("Summary rejected by the board on pricing grounds."),
                         "Summary rejected by the board on pricing grounds.")

    def test_gist_may_begin_with_the_word_gist(self):
        self.assertEqual(clean("Gist of the dispute is the delivery date."),
                         "Gist of the dispute is the delivery date.")

    def test_carriage_return_overwrites_rather_than_joins(self):
        # \r means "redraw this line" — it is how ollama animates its spinner. Converting
        # it to \n kept every frame and glued them onto the summary.
        self.assertEqual(clean("spinner\rActual summary text."), "Actual summary text.")

    def test_multiple_spinner_frames_all_discarded(self):
        self.assertEqual(clean("⠋\r⠙\r⠹\rRenewal agreed at twelve per seat."),
                         "Renewal agreed at twelve per seat.")

    def test_crlf_is_a_line_ending_not_an_overwrite(self):
        # A Windows-style line ending must not eat the line before it.
        self.assertEqual(clean("Renewal agreed today\r\nand signed on Friday."),
                         "Renewal agreed today and signed on Friday.")


if __name__ == "__main__":
    unittest.main(verbosity=2)
