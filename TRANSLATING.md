# Translating Flowyard

The user interface is translated through JSON files in [`flowyard/translations/`](flowyard/translations/).

- **`en.json` is the source.** A key is the English sentence itself ("Sign in"), and its value
  is the same sentence. Code and templates use the key: `_("Sign in")` in templates,
  `translate("Sign in")` in Python.
- **Every other file is a translation**, e.g. `cs.json`. A missing sentence is shown in English.
  A new language is one new file; it appears in the language lists by itself. In
  [`flowyard/i18n.py`](flowyard/i18n.py) its plural rule goes into `PLURAL_RULES` and `PLURAL_TAGS`
  (the tests fail until it is there), its own name into `LANGUAGE_NAMES` (without it the lists show
  its code, such as JA), and into `DECIMAL_SIGN` what stands before the tenths, when it is no point.
- The format is **i18next JSON v4**, so the files work with translation tools such as Weblate.
- **Placeholders** in curly braces (`{name}`, `{count}`) must stay as they are. They are filled by
  name, so a placeholder without one (`{}`, `{0}`) breaks the sentence and English is shown.
- **Counts** have one key per plural form: `"{count} workflow_one"`, `"{count} workflow_few"`,
  `"{count} workflow_other"`. Czech uses `one`, `few` and `other`; English `one` and `other`.
- A key may carry a **note after `#`** (`"Name#person"`) to tell two meanings apart; the note is
  never shown.

The log file and the command line are always in English.

`tests/test_translation_dictionary.py` checks that every key used in the code exists in
`en.json` and that the Czech translation is complete. For every language file it checks that
no key is written twice, that there is no key `en.json` does not have, that placeholders match
and have names, that a translated count has all the plural forms of its language, and that the
language has a plural rule. Other languages than Czech may be partial.
