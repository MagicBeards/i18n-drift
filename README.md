# i18n-drift

Find translated documentation that has fallen behind its source language.

A project translates its docs into six languages. The English source keeps
moving. Nothing tells anyone which translations are now wrong, so a translated
page keeps confidently describing behaviour that changed four months ago. That is
the problem this checks for.

```console
$ i18n-drift
source pages: 38   locales: ja (38), ko (38), zh (38)
excluded as generated: 248 pages

missing (3):
  ja/sandbox/custom-providers.md
      source page has no translation
  ko/sandbox/custom-providers.md
      source page has no translation
  zh/sandbox/custom-providers.md
      source page has no translation

orphan (3):
  ja/sessions.md
      translation has no source page; the source was renamed or removed

stale (3):
  ja/sandbox/clients.md
      source changed 12d after this translation
```

That output is from `openai/openai-agents-python` in November 2026, and all three
findings are real: the source page exists with no translation, `docs/sessions.md`
was restructured into `docs/sessions/` leaving three translated copies stranded,
and the English `sandbox/clients.md` moved twelve days after its translations did.

## Why this is not a directory diff

Three things make the naive version useless, and each one is the reason for a
design decision here.

**Generated pages are not prose.** That repository has 286 source pages; 248 of
them live under `ref/` and are generated from docstrings. They are not translated
on purpose. Counting them as missing buries the one page that really is missing,
so generated content is excluded by default. Without that, the first run reports
249 problems and nobody runs it twice.

**Bulk-generated translations have no per-file staleness.** When a locale is
produced in one commit, every file carries the same timestamp, and "source is
newer than translation" says nothing. The tool detects that and says so, instead
of printing a table of identical dates.

**A translation can be present, current, and still wrong.** Comparing heading and
code-fence counts catches a translation written once and never revisited, without
the tool needing to read either language.

## Install

Not on PyPI yet. From a checkout:

```bash
git clone https://github.com/MagicBeards/i18n-drift
cd i18n-drift
pip install .            # or: pipx install .
```

Or let pip clone for you:

```bash
pipx install git+https://github.com/MagicBeards/i18n-drift
```

The first form is the one CI exercises on Linux, macOS and Windows, so it is the
one known to work; the second is ordinary pip behaviour but has not been run
here. Once the package is published, `pipx install i18n-drift` will be the short
form.

No dependencies outside the standard library.

## Use

```bash
i18n-drift                       # check ./docs
i18n-drift path/to/repo          # check another checkout
i18n-drift --json                # machine-readable, for CI
i18n-drift --locale zh --locale ja
```

Exit code is `0` when nothing drifts and `1` when something does, so it works as
a gate. `2` means the command was wrong, not the docs.

| Flag | Meaning |
| --- | --- |
| `--docs-dir DIR` | documentation directory inside the repo (default `docs`) |
| `--locale LANG` | only check this locale; repeatable |
| `--exclude SUBSTR` | skip paths containing this; repeatable or comma separated. Replaces the default set |
| `--no-structure` | skip the heading and code-fence comparison |
| `--json` | emit JSON instead of text |
| `--quiet-notes` | hide what could not be measured |

The defaults exclude `ref/`, `reference/`, `api/`, `_generated/`, `generated/`
and any path containing `changelog`. If your generated pages live somewhere else,
pass `--exclude`.

## In CI

```yaml
- uses: MagicBeards/i18n-drift@v1
  with:
    docs-dir: docs
    fail-on: missing,orphan
```

Or without the action:

```yaml
- run: pipx run i18n-drift --json > i18n-drift.json
```

`stale` and `structure` findings are advisory in most projects — a translation
being a few days behind is normal. `missing` and `orphan` usually are not: an
orphan means the source was renamed and the translated copy is now shipping as
documentation for a page that no longer exists.

## How it decides what a locale is

A directory under `docs/` is treated as a translation on two different signals,
because the name alone is not enough in either direction:

- `zh`, `zh-CN`, `pt-BR` — a **known language code**, optionally with a region.
  The pattern alone is not enough: `ui`, `js`, `go` and `db` match it exactly as
  well as `zh` and `ja` do. On pydantic-ai, `docs/ui/` was read as a locale and
  every one of 308 source pages was reported as untranslated.
- A three-letter code such as `tlh`, either because it is a known ISO 639-2 code
  or because one of its files also exists at the docs root. A translation mirrors
  the source tree; an ordinary directory such as `sdk/` does not.
- Anything in `--exclude` (`ref/`, `api/`, `_generated/` …) is skipped before
  classification. A generated tree mirrors the source filenames, so without this
  it is indistinguishable from a translation.

A translated `README.md` or `CONTRIBUTING.md` whose English original lives at the
repository root rather than in `docs/` is not reported as an orphan.

## Named sections depend on anchors

When a translation puts an explicit `{#anchor}` on its headings, the report names
the missing sections: `missing section(s): ### Apache Airflow`. Anchors are
language-independent, so they are the only key that survives translation.

When a translation has no anchors, that comparison is abandoned and the report
falls back to a heading count. This is deliberate and it is weaker: without
anchors the only available signal is the Latin words inside a foreign heading
(`## مراقبة Grafana` slugs to `grafana`), which will never match the source and
would name every section as missing. A count cannot tell you which section is
absent, but it will not tell you the wrong one.

## What it does not do

- **It does not translate.** Nothing here calls a model.
- **It cannot read the translation.** Structure and commit times only, so a
  faithful translation of an outdated source still looks current.
- **It has no opinion about whether a page should be translated at all.** Exclude
  what you do not want translated.

## Licence

MIT.
