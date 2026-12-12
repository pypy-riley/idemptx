# Translating the README

How to translate `README.md` into a `README.<language>.md`, and the style and glossary of each language. How the
translations are kept in sync with `README.md` (the hash in their first line, the CI check) and how to add a language
is in [CONTRIBUTING.md](../CONTRIBUTING.md#readme-translations).

## Rules for every language

- Translate from `README.md`, and translate each language on its own: don't derive one translation from another,
  e.g. Simplified Chinese from Traditional Chinese with a character converter. Their terms differ.
- Translate the prose only. Keep code blocks exactly as they are, comments included, so that what readers copy is the
  same in every language. Keep inline code as it is: option and parameter names, exceptions and classes, headers,
  commands, values and version ranges. Badges and the license line stay as they are.
- Keep the structure of `README.md`: the same headings with the same emoji, and the same lists, tables and code
  blocks, in the same order.
- Translate sentence by sentence and leave nothing out, least of all where correctness depends on it: the error
  response table, *Storage failures*, *Redis Compatibility* (*ACL permissions* included), *Limitations* (the upgrade
  from 0.2.x included) and *Known limitations of the lock*. Keep every condition, number and warning, and don't soften
  what `README.md` says, such as that the lock does not make side effects happen exactly once, or that 0.2.x and 0.3.0
  must not serve the same requests at the same time.
- Use the terms of the language's glossary below, the same way throughout. The first time a term appears, its English
  name may follow in parentheses, e.g. 冪等鍵（idempotency key）.
- Translate headings. A link to a heading of the same README points to the anchor that GitHub makes from the translated
  heading: GitHub lowercases it, removes punctuation and emoji and turns each space into a hyphen, and keeps letters
  with accents or umlauts, Chinese characters, kana and Hangul, so `## 🧩 Redis 相容性` gets `#-redis-相容性`. Check
  every such link in GitHub's rendering of the file. Links to `CHANGELOG.md` keep pointing to the English changelog.
- Where `README.md` names another section in italics (*Storage failures*), name the translated heading or label. In
  Chinese, Japanese and Korean, put it in the quotation marks of the language instead of italics.
- Write each paragraph and each list item on a single line: in Chinese and Japanese, a line break inside a paragraph
  shows as a space.
- Start the file with the hash line, then the language links (the file's own language in bold, without a link), then
  a note, in the language, that the file is a translation of `README.md` and that `README.md` prevails where they
  differ, with a link to it.

## Languages

Each section gives the style conventions of a language and its glossary. Add a term to the glossary when you first
translate it, and keep the glossaries of all languages to the same list of terms where you can.
