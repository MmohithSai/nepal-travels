"""Copy translations from locale/translations.json into the .po files.

After changing any text in the templates:
    python manage.py makemessages -l hi -l ne --no-location --no-wrap -e html,txt,py \
        -i "templates/ops/*" -i "templates/pages/terms.html" -i "templates/pages/privacy.html"
    python scripts/fill_po.py        # lists anything still untranslated
    python manage.py compilemessages
"""

import json
import re
from pathlib import Path

LOCALE = Path(__file__).resolve().parent.parent / "locale"
table = json.loads((LOCALE / "translations.json").read_text(encoding="utf-8"))


def quote(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


missing = set()
for col, lang in enumerate(["hi", "ne"]):
    path = LOCALE / lang / "LC_MESSAGES" / "django.po"
    text = path.read_text(encoding="utf-8")
    text = re.sub(r'"Plural-Forms:.*?\\n"', r'"Plural-Forms: nplurals=2; plural=(n != 1);\\n"', text)
    text = text.replace("#, fuzzy\nmsgid \"\"", 'msgid ""', 1)  # the header must not be fuzzy

    def fill(m):
        msgid = json.loads(m.group(2))
        if msgid not in table:
            missing.add(msgid)
            return m.group(0)
        value = table[msgid][col]
        # makemessages guesses at new strings and marks the guess "fuzzy", which compilemessages
        # then leaves out. The table is the real translation, so the mark comes off.
        flags = re.sub(r"#, fuzzy\n|, fuzzy|fuzzy, ", "", m.group(1) or "")
        if m.group(3):  # plural entry
            return f"{flags}msgid {m.group(2)}\n{m.group(3)}msgstr[0] {quote(value[0])}\nmsgstr[1] {quote(value[1])}\n"
        return f"{flags}msgid {m.group(2)}\nmsgstr {quote(value)}\n"

    text = re.sub(
        r'(#, .*\n)?(?:#\| .*\n)*msgid ("(?:[^"\\]|\\.)+")\n(msgid_plural .*\n)?(?:msgstr(?:\[\d\])? ".*"\n*)+', fill, text
    )
    path.write_text(text, encoding="utf-8", newline="\n")

print("Untranslated:", *sorted(missing), sep="\n  ") if missing else print("All strings translated.")
