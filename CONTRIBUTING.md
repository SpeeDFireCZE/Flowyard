# Contributing to Flowyard

Thank you for helping. A few rules keep the project healthy and its license honest.

## Developer Certificate of Origin

Every commit must be signed off (`git commit -s`), which certifies the
[Developer Certificate of Origin](https://developercertificate.org/): you wrote the
change or have the right to submit it under the project's license. Flowyard has no
contributor license agreement, so nobody can relicense your work as a closed product.

## Clean room

Flowyard is an independent project. Contributions must not contain code, texts, icons,
styles or translations taken from n8n or any other product whose license does not allow
it. By submitting a contribution you confirm:

> I have not viewed or copied n8n source code for this contribution.

Concepts (nodes, connections, items, triggers, `{{ }}` expressions) are fine; copying is not.

## Code and tests

- Code, identifiers, database columns, log messages and tests are written in English.
  User interface texts are translated through `flowyard/translations/`.
- Every feature works on both SQLite and PostgreSQL. Run `./run_tests.sh`: the whole suite on SQLite, and the
  tests that depend on the database engine (marker `database`) on PostgreSQL too. A test that depends on it
  belongs in `DATABASE_MODULES` of `tests/conftest.py`, or carries `@pytest.mark.database`.
- Write the failing test first, then the code.

## Dependencies

- Every dependency is pinned to one version: Python packages in `requirements.txt`,
  `requirements-dev.txt` and `constraints.txt`, the editor's in `frontend/package.json` and its
  lock. After a change of the editor's, run `frontend/vendor.sh`, so `frontend/vendor/` keeps a
  copy of every package and the editor builds without the npm registry (`frontend/install.sh`).
- Before a release, and after every change of a dependency, run
  `.venv/bin/python tools/check_vulnerabilities.py`: it asks [OSV](https://osv.dev) about every
  pinned package, Python and npm, and fails when one is known to be vulnerable.

## Releases

Releases are cut as the same author's Jellyscope cuts them.

- **The public branch moves at a release only.** Work happens elsewhere; `main` of the public repository gets one
  commit per release, `Release X.Y.Z`. *Update and restart* in Settings installs the tag of the release it showed,
  so what an admin approves is what gets installed.
- **Version numbers:** a new feature raises the minor version, an improvement or a fix of an existing one the patch
  version, also when it is big.
- **The steps of a release:**
  1. set `__version__` in `flowyard/__init__.py` and the same version of the editor (`npm version X.Y.Z
     --no-git-tag-version` in `frontend/`, which writes `package.json` and its lock);
  2. turn `## Unreleased` of `CHANGELOG.md` into `## X.Y.Z` (and start a new, empty `## Unreleased`);
  3. run the whole suite on both databases (`./run_tests.sh --full`) and `tools/check_vulnerabilities.py`;
  4. commit `Release X.Y.Z`;
  5. tag it with an annotated tag named by the version alone, no `v`, whose message is the version and one short
     sentence about the main thing of the release: `git tag -a 1.2.3 -m "1.2.3 – Forms with pages, and a database move"`.
     The message becomes the release's title; the version in the code must equal the tag.
- **Release notes** are the version's section of `CHANGELOG.md`, short, in this order:
  1. one or two sentences on what the release brings; below them, only when an operator has something to do,
     a line `**Before you upgrade:** …`;
  2. the sections that have content, in this order: `### ✨ Features`, `### 🐛 Fixes` (a security fix starts with
     `Security:`; only faults that a released version had, never one made and mended since: nobody could meet it),
     `### 🔧 Changes`, `### 📚 Documentation`, `### 🌍 Translations`, `### New Contributors`;
  3. at the end `**Full Changelog**: https://github.com/<owner>/flowyard/compare/A...B`, as a bare address, of
     this release.
- **A line of the notes:** one line of 5 to 12 words, a capital first and no full stop, in the imperative
  (`Add …`, `Fix …`, `Show …`), identifiers in `code`, no sub-items. A change from somebody's pull request ends
  with its number and author in brackets, written bare (GitHub links them itself); the maintainer's own work
  carries neither. Details belong to commits and specs, not to the notes.
