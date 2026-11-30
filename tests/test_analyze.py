#!/usr/bin/env python3
"""Unit tests for analyze-call.py.

Every test here stubs `run_claude` — nothing in this file talks to the network, sends a
transcript anywhere, or costs money. What is under test is the logic around the model call:
what gets sent, what gets written, and above all what does NOT get sent.
"""

import importlib.util
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location(
    "analyze_call", os.path.join(HERE, "..", "bin", "analyze-call.py"))
ac = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ac)


def make_call(tmp, transcript, name="2026-08-30_1200-test"):
    d = os.path.join(tmp, name)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "transcript.txt"), "w", encoding="utf-8") as f:
        f.write(transcript)
    with open(os.path.join(d, "meta.json"), "w") as f:
        json.dump({"label": "test", "mode": "call"}, f)
    return d


LONG = "\n".join(f"[00:00:{i:02d}] Me: line {i} of a call long enough to be worth analysing"
                 for i in range(10))


class StubClaude:
    """Records every call made to the model, and returns canned replies in order."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []          # (prompt, stdin_text, timeout)

    def __call__(self, prompt, stdin_text, timeout):
        self.calls.append((prompt, stdin_text, timeout))
        return self.replies.pop(0) if self.replies else None


class AnalyzeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._real = ac.run_claude

    def tearDown(self):
        ac.run_claude = self._real

    def run_main(self, d, *extra):
        sys.argv = ["analyze-call.py", d, "--timeout", "5", *extra]
        return ac.main()

    # --- classification -----------------------------------------------------
    def test_classify_extracts_bare_label(self):
        ac.run_claude = StubClaude("WORK")
        self.assertEqual(ac.classify("anything", 5), "WORK")

    def test_classify_survives_a_chatty_model(self):
        # Models wrap the answer in a sentence however firmly you ask them not to.
        ac.run_claude = StubClaude("Based on the content, this is an INTERVIEW transcript.")
        self.assertEqual(ac.classify("anything", 5), "INTERVIEW")

    def test_classify_returns_none_on_unknown_label(self):
        ac.run_claude = StubClaude("BANANA")
        self.assertIsNone(ac.classify("anything", 5))

    def test_classify_returns_none_when_model_fails(self):
        ac.run_claude = StubClaude(None)
        self.assertIsNone(ac.classify("anything", 5))

    def test_classify_sends_only_a_short_excerpt(self):
        # Sending less of a private call to make this decision is the entire reason
        # classification is a separate step from analysis.
        stub = StubClaude("PERSONAL")
        ac.run_claude = stub
        ac.classify("x" * 50000, 5)
        self.assertLessEqual(len(stub.calls[0][1]), 4000)

    # --- the privacy rule ---------------------------------------------------
    def test_personal_call_is_never_analysed(self):
        stub = StubClaude("PERSONAL", "SHOULD NOT BE REACHED")
        ac.run_claude = stub
        d = make_call(self.tmp, LONG)
        self.run_main(d)
        self.assertFalse(os.path.exists(os.path.join(d, "analysis.md")))
        self.assertEqual(len(stub.calls), 1, "a second call would mean the transcript was sent")

    def test_personal_call_still_records_its_type(self):
        ac.run_claude = StubClaude("PERSONAL")
        d = make_call(self.tmp, LONG)
        self.run_main(d)
        meta = json.load(open(os.path.join(d, "meta.json")))
        self.assertEqual(meta["call_type"], "PERSONAL")
        self.assertIs(meta["analyzed"], False)

    def test_personal_can_be_analysed_when_explicitly_asked(self):
        ac.run_claude = StubClaude("PERSONAL", "## Primary points\nA chat.\n## Action items\nNone.\n## Sentiment\nNeutral.")
        d = make_call(self.tmp, LONG)
        self.run_main(d, "--include-personal")
        self.assertTrue(os.path.exists(os.path.join(d, "analysis.md")))

    # --- writing the analysis ----------------------------------------------
    def test_writes_analysis_and_stamps_meta(self):
        ac.run_claude = StubClaude("WORK", "## Primary points\nShip it.\n## Action items\nNone.\n## Sentiment\nNeutral.")
        d = make_call(self.tmp, LONG)
        self.run_main(d)
        body = open(os.path.join(d, "analysis.md")).read()
        self.assertIn("Ship it.", body)
        self.assertIn("**Call type:** WORK", body)
        meta = json.load(open(os.path.join(d, "meta.json")))
        self.assertEqual(meta["call_type"], "WORK")
        self.assertIs(meta["analyzed"], True)
        self.assertEqual(meta["analysis_language"], "English")

    def test_each_type_gets_its_own_prompt(self):
        for kind, needle in [("INTERVIEW", "Competencies"),
                             ("WORK", "Blockers"),
                             ("SALES", "Objections")]:
            stub = StubClaude(kind, "body")
            ac.run_claude = stub
            d = make_call(self.tmp, LONG, name=f"call-{kind}")
            self.run_main(d)
            self.assertIn(needle, stub.calls[1][0], f"{kind} did not get its own prompt")

    def test_unknown_type_falls_back_to_the_generic_prompt(self):
        stub = StubClaude("OTHER", "body")
        ac.run_claude = stub
        d = make_call(self.tmp, LONG)
        self.run_main(d)
        self.assertIn("What this was", stub.calls[1][0])

    def test_accuracy_rules_are_always_sent(self):
        # These are what stop the model naming a speaker `Them:` never identified.
        stub = StubClaude("WORK", "body")
        ac.run_claude = stub
        d = make_call(self.tmp, LONG)
        self.run_main(d)
        prompt = stub.calls[1][0]
        self.assertIn("does not distinguish between people", prompt)
        self.assertIn("misheard", prompt)

    # --- common sections and language ----------------------------------------
    def test_every_type_gets_points_action_items_and_sentiment(self):
        for kind in ("INTERVIEW", "WORK", "SALES", "OTHER"):
            stub = StubClaude(kind, "body")
            ac.run_claude = stub
            d = make_call(self.tmp, LONG, name=f"common-{kind}")
            self.run_main(d)
            prompt = stub.calls[1][0]
            for heading in ("## Primary points", "## Action items", "## Sentiment"):
                self.assertIn(heading, prompt, f"{kind} prompt lacks {heading}")
            # common sections come before the type's own
            self.assertLess(prompt.index("## Sentiment"),
                            prompt.index(ac.PROMPTS[kind].split("## ")[1].split("\n")[0]))

    def test_analysis_is_written_in_english_by_default(self):
        stub = StubClaude("WORK", "body")
        ac.run_claude = stub
        os.environ.pop("CALLREC_ANALYSIS_LANG", None)
        self.run_main(make_call(self.tmp, LONG))
        self.assertIn("Write the whole analysis in English", stub.calls[1][0])
        self.assertNotIn("{lang}", stub.calls[1][0])

    def test_analysis_language_can_be_chosen(self):
        stub = StubClaude("WORK", "body")
        ac.run_claude = stub
        self.run_main(make_call(self.tmp, LONG), "--lang", "Hebrew")
        self.assertIn("Write the whole analysis in Hebrew", stub.calls[1][0])

    def test_analysis_language_from_env(self):
        stub = StubClaude("WORK", "body")
        ac.run_claude = stub
        os.environ["CALLREC_ANALYSIS_LANG"] = "French"
        try:
            self.run_main(make_call(self.tmp, LONG))
        finally:
            del os.environ["CALLREC_ANALYSIS_LANG"]
        self.assertIn("Write the whole analysis in French", stub.calls[1][0])

    def test_detected_languages_reach_the_prompt_and_the_header(self):
        stub = StubClaude("WORK", "## Primary points\n- x\n## Action items\nNone.\n## Sentiment\nNeutral.")
        ac.run_claude = stub
        d = make_call(self.tmp, LONG)
        with open(os.path.join(d, "meta.json"), "w") as f:
            json.dump({"label": "t", "languages": {"me": "he", "them": "ar"}}, f)
        self.run_main(d)
        self.assertIn("me=he, them=ar", stub.calls[1][0])
        body = open(os.path.join(d, "analysis.md"), encoding="utf-8").read()
        self.assertIn("**Language:** me=he, them=ar", body)

    def test_text_before_the_first_heading_is_dropped(self):
        ac.run_claude = StubClaude(
            "WORK", "Detected transcript language per track: me=he\n\n## Primary points\n- x\n## Action items\nNone.\n## Sentiment\nNeutral.")
        d = make_call(self.tmp, LONG)
        self.run_main(d)
        body = open(os.path.join(d, "analysis.md"), encoding="utf-8").read()
        self.assertNotIn("Detected transcript language", body)
        self.assertIn("## Primary points\n- x", body)

    def test_reply_without_the_common_sections_writes_nothing(self):
        for reply in ("I can't help with analysing this conversation.",
                      "## Decisions\nShip it.",
                      "## Primary points\n- x\n## Action items\nNone."):   # no Sentiment
            ac.run_claude = StubClaude("WORK", reply)
            d = make_call(self.tmp, LONG, name=f"bad-{len(reply)}")
            self.run_main(d)
            self.assertFalse(os.path.exists(os.path.join(d, "analysis.md")), reply)
            self.assertIs(json.load(open(os.path.join(d, "meta.json")))["analyzed"], False)

    def test_a_first_heading_at_another_level_is_kept(self):
        ac.run_claude = StubClaude(
            "WORK", "Sure.\n# Primary points\n- kept\n## Action items\nNone.\n## Sentiment\nok")
        d = make_call(self.tmp, LONG)
        self.run_main(d)
        body = open(os.path.join(d, "analysis.md"), encoding="utf-8").read()
        self.assertIn("# Primary points\n- kept", body)
        self.assertNotIn("Sure.", body)

    def test_non_english_transcript_is_classified_and_analysed(self):
        stub = StubClaude("WORK", "## Primary points\n- budget\n## Action items\nNone.\n## Sentiment\nNeutral.")
        ac.run_claude = stub
        hebrew = "\n".join(f"[00:00:{i:02d}] Them: דני, תשלח את הדוח עד יום חמישי"
                           for i in range(10))
        d = make_call(self.tmp, hebrew)
        self.run_main(d)
        self.assertIn("any language", stub.calls[0][0])
        self.assertIn("דני", stub.calls[1][1])      # transcript sent intact, not mangled
        self.assertTrue(os.path.exists(os.path.join(d, "analysis.md")))

    # --- failure is silent, never invented ----------------------------------
    def test_no_analysis_written_when_the_model_fails(self):
        ac.run_claude = StubClaude("WORK", None)
        d = make_call(self.tmp, LONG)
        self.run_main(d)
        self.assertFalse(os.path.exists(os.path.join(d, "analysis.md")))
        self.assertIs(json.load(open(os.path.join(d, "meta.json")))["analyzed"], False)

    def test_no_analysis_written_when_classification_fails(self):
        ac.run_claude = StubClaude(None)
        d = make_call(self.tmp, LONG)
        self.run_main(d)
        self.assertFalse(os.path.exists(os.path.join(d, "analysis.md")))

    def test_short_transcript_is_skipped_entirely(self):
        stub = StubClaude("WORK", "body")
        ac.run_claude = stub
        d = make_call(self.tmp, "[00:00:00] Me: Hello?\n")
        self.run_main(d)
        self.assertEqual(stub.calls, [], "a mis-click should not reach the model at all")

    def test_missing_transcript_is_not_an_error(self):
        d = os.path.join(self.tmp, "empty")
        os.makedirs(d)
        ac.run_claude = StubClaude("WORK", "body")
        self.assertEqual(self.run_main(d), 0)

    # --- reruns -------------------------------------------------------------
    def test_existing_analysis_is_not_redone(self):
        d = make_call(self.tmp, LONG)
        with open(os.path.join(d, "analysis.md"), "w") as f:
            f.write("keep me")
        stub = StubClaude("WORK", "## Primary points\nnew body\n## Action items\nNone.\n## Sentiment\nNeutral.")
        ac.run_claude = stub
        self.run_main(d)
        self.assertEqual(open(os.path.join(d, "analysis.md")).read(), "keep me")
        self.assertEqual(stub.calls, [])

    def test_force_redoes_it(self):
        d = make_call(self.tmp, LONG)
        with open(os.path.join(d, "analysis.md"), "w") as f:
            f.write("old")
        ac.run_claude = StubClaude("WORK", "## Primary points\nnew body\n## Action items\nNone.\n## Sentiment\nNeutral.")
        self.run_main(d, "--force")
        self.assertIn("new body", open(os.path.join(d, "analysis.md")).read())

    # --- long calls ---------------------------------------------------------
    def test_excerpt_keeps_head_and_tail(self):
        # Truncating to just the head would drop every decision, which are made at the end.
        text = "HEAD" + ("x" * 100000) + "TAIL"
        got = ac.excerpt(text)
        self.assertTrue(got.startswith("HEAD"))
        self.assertTrue(got.endswith("TAIL"))
        self.assertIn("omitted for length", got)

    def test_long_call_folded_into_one_paragraph_is_analysed(self):
        # One speaker talking for minutes is one line after merge-tracks folds it.
        stub = StubClaude("OTHER", "## Primary points\n- x\n## Action items\nNone.\n## Sentiment\nN.")
        ac.run_claude = stub
        d = make_call(self.tmp, "[00:00:00] Room: " + "we talked about the budget. " * 200)
        self.run_main(d)
        self.assertEqual(len(stub.calls), 2)
        self.assertTrue(os.path.exists(os.path.join(d, "analysis.md")))

    def test_short_transcripts_are_sent_whole(self):
        text = "[00:00:00] Me: short enough\n" * 3
        self.assertEqual(ac.excerpt(text), text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
