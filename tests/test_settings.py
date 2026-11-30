#!/usr/bin/env python3
"""Unit tests for the settings file, the translation table, and the localised PDF page."""

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(HERE, "..", "bin")


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, os.path.join(BIN, file))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cs = load("callrec_settings", "callrec-settings.py")
rp = load("render_pdf", "render-pdf.py")
ac = load("analyze_call", "analyze-call.py")
STRINGS = json.load(open(os.path.join(BIN, "callrec-strings.json"), encoding="utf-8"))
LANGS = STRINGS["_order"]


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self._env = {k: os.environ.get(k) for k in ("CALLREC_DIR", "CALLREC_ANALYSIS_LANG")}
        os.environ["CALLREC_DIR"] = self.dir
        os.environ.pop("CALLREC_ANALYSIS_LANG", None)

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_defaults_are_english_with_no_file(self):
        self.assertEqual(cs.get("summary-language"), "en")
        self.assertEqual(cs.get("interface-language"), "en")
        self.assertEqual(cs.summary_name(), "English")

    def test_set_accepts_code_english_and_native_names(self):
        for value, code in (("he", "he"), ("Arabic", "ar"), ("हिन्दी", "hi"), ("FRENCH", "fr")):
            self.assertEqual(cs.set_value("summary-language", value), code)
            self.assertEqual(cs.get("summary-language"), code)

    def test_two_settings_are_independent(self):
        cs.set_value("summary-language", "he")
        cs.set_value("interface-language", "es")
        self.assertEqual(cs.get("summary-language"), "he")
        self.assertEqual(cs.get("interface-language"), "es")
        self.assertEqual(cs.summary_name(), "Hebrew")

    def test_unknown_language_is_refused_and_file_untouched(self):
        cs.set_value("summary-language", "it")
        with self.assertRaises(SystemExit):
            cs.set_value("summary-language", "Klingon")
        with self.assertRaises(SystemExit):
            cs.set_value("colour", "en")
        self.assertEqual(cs.get("summary-language"), "it")

    def test_broken_or_odd_file_falls_back_to_english(self):
        path = os.path.join(self.dir, "settings.json")
        for content in ("{not json", "[1, 2]", '{"summary_language": "xx"}', "",
                        '{"summary_language": 7}', '{"summary_language": null}'):
            with open(path, "w") as f:
                f.write(content)
            self.assertEqual(cs.get("summary-language"), "en", content)

    def test_env_overrides_the_file_for_the_summary(self):
        cs.set_value("summary-language", "he")
        os.environ["CALLREC_ANALYSIS_LANG"] = "Portuguese"
        self.assertEqual(cs.summary_name(), "Portuguese")    # free text reaches the model
        self.assertEqual(cs.summary_code(), "en")            # no PDF labels for it: English
        os.environ["CALLREC_ANALYSIS_LANG"] = "French"
        self.assertEqual(cs.summary_code(), "fr")

    def test_call_language_defaults_to_auto_and_accepts_auto(self):
        self.assertEqual(cs.get("call-language"), "auto")
        self.assertEqual(cs.set_value("call-language", "বাংলা"), "bn")
        self.assertEqual(cs.get("call-language"), "bn")
        self.assertEqual(cs.set_value("call-language", "AUTO"), "auto")
        self.assertEqual(cs.get("call-language"), "auto")
        with self.assertRaises(SystemExit):
            cs.set_value("call-language", "Klingon")
        with self.assertRaises(SystemExit):
            cs.set_value("summary-language", "auto")       # only the call language has auto
        with open(os.path.join(self.dir, "settings.json"), "w") as f:
            f.write('{"call_language": 3}')
        self.assertEqual(cs.get("call-language"), "auto")

    def test_ui_string_follows_interface_language_with_substitution(self):
        cs.set_value("interface-language", "he")
        self.assertEqual(cs.ui("notif_body", n=12), "קטעים: 12 · לחיצה ימנית על הנקודה לפתיחת הסיכום")
        self.assertEqual(cs.ui("no_such_key"), "no_such_key")

    def test_cli_round_trip(self):
        env = dict(os.environ, CALLREC_DIR=self.dir)
        run = lambda *a: subprocess.run([sys.executable, os.path.join(BIN, "callrec-settings.py"), *a],
                                        capture_output=True, text=True, env=env)
        self.assertEqual(run("set", "summary-language", "Español").returncode, 0)
        self.assertEqual(run("summary-code").stdout.strip(), "es")
        self.assertEqual(run("summary-name").stdout.strip(), "Spanish")
        self.assertNotEqual(run("set", "summary-language", "nope").returncode, 0)
        self.assertIn("summary-language", run("show").stdout)


class TranslationTableTest(unittest.TestCase):
    def leaves(self, node, path=""):
        if isinstance(node, dict) and set(node) == set(LANGS):
            yield path, node
        elif isinstance(node, dict):
            for k, v in node.items():
                if k != "_languages":
                    yield from self.leaves(v, f"{path}/{k}")

    def test_language_list_is_consistent(self):
        self.assertEqual(len(LANGS), 27)
        self.assertEqual(len(set(LANGS)), len(LANGS))
        self.assertEqual(set(LANGS), set(STRINGS["_languages"]))
        for code in LANGS:
            names = STRINGS["_languages"][code]
            self.assertTrue(names["english"] and names["native"], code)

    def test_every_string_exists_in_all_languages(self):
        count = 0
        for path, table in self.leaves(STRINGS):
            count += 1
            for lang in LANGS:
                self.assertTrue(table[lang].strip(), f"{path} empty in {lang}")
        self.assertGreater(count, 50)          # the walk actually found the table

    def test_placeholders_survive_translation(self):
        for path, table in self.leaves(STRINGS):
            want = set(re.findall(r"\{\w+\}", table["en"]))
            for lang in LANGS:
                self.assertEqual(set(re.findall(r"\{\w+\}", table[lang])), want, f"{path} {lang}")

    def test_every_heading_the_prompts_ask_for_is_translated(self):
        prompts = ac.COMMON_SECTIONS + "".join(ac.PROMPTS.values())
        asked = set(re.findall(r"(?m)^## (.+)$", prompts))
        self.assertTrue(asked)
        self.assertEqual(asked - set(STRINGS["pdf"]["headings"]), set())

    def test_app_uses_only_keys_that_exist(self):
        swift = open(os.path.join(HERE, "..", "app", "CallRecBar.swift"), encoding="utf-8").read()
        used = set(re.findall(r'\btr\("(\w+)"', swift))
        self.assertTrue(used)
        self.assertEqual(used - set(STRINGS["ui"]), set())


class LocalisedPdfTest(unittest.TestCase):
    MD = "## Primary points\n- x\n## Action items\nNone.\n## Sentiment\nok\n## Objections\n- y"
    META = {"label": "t", "duration_seconds": 125, "call_type": "SALES"}

    def test_hebrew_page_is_rtl_with_translated_labels(self):
        page = rp.build_html("d", self.META, self.MD, "he")
        self.assertIn('<html lang="he" dir="rtl">', page)
        for word in ("נקודות עיקריות", "משימות לביצוע", "סנטימנט", "התנגדויות", "מכירות", "2 דק׳"):
            self.assertIn(word, page)
        self.assertNotIn(">Primary points<", page)

    def test_language_name_works_as_well_as_code(self):
        self.assertIn('lang="ar" dir="rtl"', rp.build_html("d", self.META, self.MD, "Arabic"))

    def test_ltr_languages_and_unknown_fall_back(self):
        self.assertIn('<html lang="fr" dir="ltr">', rp.build_html("d", self.META, self.MD, "fr"))
        page = rp.build_html("d", self.META, self.MD, "Klingon")
        self.assertIn('<html lang="en" dir="ltr">', page)
        self.assertIn(">Primary points<", page)

    def test_unknown_heading_is_left_as_written(self):
        page = rp.build_html("d", {}, "## Something new\n- x", "it")
        self.assertIn(">Something new<", page)


if __name__ == "__main__":
    unittest.main(verbosity=1)
