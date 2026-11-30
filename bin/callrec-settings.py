#!/usr/bin/env python3
"""FreeCallRecorder settings: which language the summary is written in, and which language
the app speaks. One small JSON file, `settings.json` in the calls folder.

    callrec-settings.py show
    callrec-settings.py set summary-language Hebrew      # code, English or native name
    callrec-settings.py set interface-language fr
    callrec-settings.py summary-name      # English name, for the model prompt
    callrec-settings.py summary-code      # language code, for PDF labels
    callrec-settings.py interface-code
    callrec-settings.py set call-language bn             # or "auto" (the default)
    callrec-settings.py call-language-code   # "auto" or a code, for transcription
    callrec-settings.py ui <key> [name=value ...]   # one interface string, translated

The env var CALLREC_ANALYSIS_LANG still wins over the file for the summary language, so a
script or test can pin it. Every reader falls back to English: a missing or broken settings
file must never stop a transcript or an analysis.
"""

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
STRINGS = os.environ.get("CALLREC_STRINGS") or os.path.join(HERE, "callrec-strings.json")
KEYS = {"summary-language": "summary_language", "interface-language": "interface_language",
        "call-language": "call_language"}
# call-language may also be "auto": whisper decides, which is right for nearly every language.
# Set it only for a language whisper mis-detects (Bengali is heard as Hindi).
AUTO = "auto"


def settings_path():
    return os.path.join(os.environ.get("CALLREC_DIR") or os.path.expanduser("~/Calls"),
                        "settings.json")


def load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def strings():
    return load_json(STRINGS)


def languages():
    return strings().get("_languages") or {"en": {"english": "English", "native": "English"}}


def to_code(value):
    """A code, English name or native name -> code. None when it is none of those."""
    if not isinstance(value, str) or not value.strip():
        return None
    v = value.strip().lower()
    for code, names in languages().items():
        if v in (code, names.get("english", "").lower(), names.get("native", "").lower()):
            return code
    return None


def get(key):
    value = load_json(settings_path()).get(KEYS[key])
    if key == "call-language":
        return to_code(value) or AUTO
    return to_code(value) or "en"


def summary_name():
    env = (os.environ.get("CALLREC_ANALYSIS_LANG") or "").strip()
    if env:
        return env                       # free text on purpose: any language the model knows
    return languages().get(get("summary-language"), {}).get("english", "English")


def summary_code():
    env = (os.environ.get("CALLREC_ANALYSIS_LANG") or "").strip()
    if env:
        return to_code(env) or "en"      # PDF labels exist for the seven, English otherwise
    return get("summary-language")


def ui(key, lang=None, **subs):
    table = (strings().get("ui") or {}).get(key) or {}
    text = table.get(lang or get("interface-language")) or table.get("en") or key
    for k, v in subs.items():
        text = text.replace("{" + k + "}", str(v))
    return text


def set_value(key, value):
    if key not in KEYS:
        sys.exit(f"unknown setting: {key} (use {' or '.join(KEYS)})")
    code = AUTO if key == "call-language" and str(value).strip().lower() == AUTO else to_code(value)
    if not code:
        sys.exit(f"unknown language: {value} (one of: "
                 + ", ".join(f"{c} {n['english']}" for c, n in languages().items()) + ")")
    path = settings_path()
    data = load_json(path)
    data[KEYS[key]] = code
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)
    return code


def show():
    langs = languages()
    for key in KEYS:
        code = get(key)
        n = langs.get(code, {})
        names = f"{n.get('english', '')} ({n.get('native', '')})" if n else "(whisper detects it)"
        print(f"{key:<20} {code}  {names}")
    if os.environ.get("CALLREC_ANALYSIS_LANG"):
        print(f"(CALLREC_ANALYSIS_LANG={os.environ['CALLREC_ANALYSIS_LANG']} overrides "
              "summary-language)")
    print("available: " + ", ".join(f"{c} {n['native']}" for c, n in langs.items()))


def main(argv):
    if not argv or argv[0] == "show":
        show()
    elif argv[0] == "set" and len(argv) == 3:
        code = set_value(argv[1], argv[2])
        print(f"{argv[1]} → {code} {languages().get(code, {}).get('english', '')}".rstrip())
    elif argv[0] == "summary-name":
        print(summary_name())
    elif argv[0] == "summary-code":
        print(summary_code())
    elif argv[0] == "interface-code":
        print(get("interface-language"))
    elif argv[0] == "call-language-code":
        print(get("call-language"))
    elif argv[0] == "ui" and len(argv) >= 2:
        subs = dict(a.split("=", 1) for a in argv[2:] if "=" in a)
        print(ui(argv[1], **subs))
    else:
        sys.exit(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
