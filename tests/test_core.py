"""Behaviour the tool has to keep.

Each test builds a small docs tree on disk rather than mocking the filesystem,
because the interesting failures here are about how real trees are laid out:
locale directories that look like ordinary directories, generated pages mixed in
with prose, and repositories where every translation shares one commit time.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from i18n_drift.cli import main
from i18n_drift.core import (
    DEFAULT_EXCLUDE,
    check,
    discover,
    heading_identities,
    missing_headings,
    structural_fingerprint,
)


def write(root: Path, rel: str, text: str = "# Title\n\nbody\n") -> Path:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target


def make_repo(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        write(tmp_path, rel, text)
    return tmp_path


def kinds(report) -> list[tuple[str, str | None, str]]:
    return [(f.kind, f.locale, f.path) for f in report.findings]


# --- discovery -----------------------------------------------------------------


def test_locale_directories_are_recognised_in_their_common_shapes(tmp_path: Path):
    make_repo(
        tmp_path,
        {
            "docs/guide.md": "# A\n",
            "docs/zh/guide.md": "# A\n",
            "docs/zh-CN/guide.md": "# A\n",
            "docs/pt-BR/guide.md": "# A\n",
            "docs/models/guide.md": "# A\n",  # not a locale: too long
        },
    )
    by_locale, source, _ = discover(tmp_path / "docs")
    assert set(by_locale) == {"zh", "zh-CN", "pt-BR"}
    assert "models/guide.md" in source


def test_generated_reference_pages_are_excluded_by_default(tmp_path: Path):
    """Without this the report is buried: a real repo had 248 such pages to 38 prose."""
    make_repo(
        tmp_path,
        {
            "docs/guide.md": "# A\n",
            "docs/ref/agent.md": "# A\n",
            "docs/api/x.md": "# A\n",
            "docs/_generated/y.md": "# A\n",
            "docs/zh/guide.md": "# A\n",
        },
    )
    by_locale, source, excluded = discover(tmp_path / "docs")
    assert source == {"guide.md"}
    assert excluded == 3
    assert by_locale["zh"] == {"guide.md"}


def test_an_unlisted_locale_directory_is_skipped_not_reclassified(tmp_path: Path):
    """Reclassifying it as source would report docs/ja/x.md as missing from docs/zh/."""
    make_repo(
        tmp_path,
        {
            "docs/guide.md": "# A\n",
            "docs/zh/guide.md": "# A\n",
            "docs/ja/guide.md": "# A\n",
        },
    )
    by_locale, source, _ = discover(tmp_path / "docs", locales=("zh",))
    assert set(by_locale) == {"zh"}
    assert source == {"guide.md"}
    assert not any(p.startswith("ja/") for p in source)


def test_excluding_everything_leaves_nothing_to_report(tmp_path: Path):
    make_repo(tmp_path, {"docs/guide.md": "# A\n", "docs/zh/guide.md": "# A\n"})
    by_locale, source, excluded = discover(tmp_path / "docs", exclude=("guide",))
    assert source == set()
    assert by_locale == {}
    assert excluded == 2


# --- missing and orphan --------------------------------------------------------


def test_a_source_page_with_no_translation_is_missing(tmp_path: Path):
    make_repo(
        tmp_path,
        {
            "docs/a.md": "# A\n",
            "docs/b.md": "# B\n",
            "docs/zh/a.md": "# A\n",
        },
    )
    report = check(tmp_path, compare_structure=False)
    assert ("missing", "zh", "b.md") in kinds(report)


def test_a_translation_with_no_source_page_is_an_orphan(tmp_path: Path):
    """This is the case that ships wrong docs: the source was renamed, the copy stayed."""
    make_repo(
        tmp_path,
        {
            "docs/a.md": "# A\n",
            "docs/zh/a.md": "# A\n",
            "docs/zh/gone.md": "# Gone\n",
        },
    )
    report = check(tmp_path, compare_structure=False)
    assert ("orphan", "zh", "gone.md") in kinds(report)


def test_a_clean_tree_reports_nothing(tmp_path: Path):
    make_repo(tmp_path, {"docs/a.md": "# A\n", "docs/zh/a.md": "# A\n"})
    report = check(tmp_path, compare_structure=False)
    assert report.findings == []
    assert report.source_pages == 1


def test_no_docs_directory_is_a_note_not_a_crash(tmp_path: Path):
    report = check(tmp_path)
    assert report.findings == []
    assert any("no documentation directory" in n for n in report.notes)


def test_a_tree_with_no_locales_is_a_note_not_a_crash(tmp_path: Path):
    make_repo(tmp_path, {"docs/a.md": "# A\n"})
    report = check(tmp_path)
    assert report.findings == []
    assert any("no locale directories" in n for n in report.notes)


# --- structure -----------------------------------------------------------------


def test_heading_drift_is_flagged(tmp_path: Path):
    source = "# One\n\n## Two\n\n## Three\n\n## Four\n\n```\nx\n```\n"
    translated = "# One\n\ntext only\n"
    make_repo(tmp_path, {"docs/a.md": source, "docs/zh/a.md": translated})
    report = check(tmp_path)
    assert ("structure", "zh", "a.md") in kinds(report)


def test_a_faithful_translation_is_not_flagged(tmp_path: Path):
    source = "# One\n\n## Two\n\n```\nx\n```\n"
    # Same structure, different words, which is what translation looks like.
    translated = "# 一\n\n## 二\n\n```\nx\n```\n"
    make_repo(tmp_path, {"docs/a.md": source, "docs/zh/a.md": translated})
    report = check(tmp_path)
    assert [k for k in kinds(report) if k[0] == "structure"] == []


def test_fingerprint_ignores_hashes_inside_code_fences(tmp_path: Path):
    """A YAML or shell comment is not a heading; counting it compares code samples."""
    fenced = write(
        tmp_path,
        "a.md",
        "# Title\n\n```yaml\n# a comment\n# another comment\n```\n",
    )
    plain = write(tmp_path, "b.md", "# Title\n\n```yaml\nkey: value\n```\n")
    assert structural_fingerprint(fenced)[0] == 1
    assert structural_fingerprint(fenced) == structural_fingerprint(plain)


def test_fingerprint_ignores_links_inside_code_fences(tmp_path: Path):
    fenced = write(tmp_path, "a.md", "```\n[not a link](x)\n```\n")
    assert structural_fingerprint(fenced)[2] == 0

def test_fingerprint_counts_structure_not_content(tmp_path: Path):
    a = write(tmp_path, "a.md", "# H\n\ntext\n\n```py\nx\n```\n[link](http://x)\n")
    b = write(tmp_path, "b.md", "# 题\n\n正文\n\n```py\nx\n```\n[链接](http://x)\n")
    assert structural_fingerprint(a) == structural_fingerprint(b)


# --- staleness -----------------------------------------------------------------


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        env={
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
            "PATH": "/usr/bin:/bin:/usr/local/bin",
        },
    )


def _commit_at(repo: Path, when: str, message: str) -> None:
    _git(repo, "add", "-A")
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-q", "-m", message],
        check=True,
        capture_output=True,
        env={
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
            "GIT_AUTHOR_DATE": when,
            "GIT_COMMITTER_DATE": when,
            "PATH": "/usr/bin:/bin:/usr/local/bin",
        },
    )


def test_a_source_that_moved_after_the_translation_is_stale(tmp_path: Path):
    make_repo(tmp_path, {"docs/a.md": "# A\n", "docs/zh/a.md": "# A\n"})
    _git(tmp_path, "init", "-q")
    _commit_at(tmp_path, "2026-01-01T00:00:00", "translate")

    write(tmp_path, "docs/a.md", "# A\n\nnew section\n")
    _commit_at(tmp_path, "2026-03-01T00:00:00", "update source")

    report = check(tmp_path, compare_structure=False)
    stale = [f for f in report.findings if f.kind == "stale"]
    assert len(stale) == 1
    assert stale[0].path == "a.md"
    assert "59d" in stale[0].detail


def test_a_translation_newer_than_its_source_is_not_stale(tmp_path: Path):
    make_repo(tmp_path, {"docs/a.md": "# A\n", "docs/zh/a.md": "# A\n"})
    _git(tmp_path, "init", "-q")
    _commit_at(tmp_path, "2026-01-01T00:00:00", "first")
    write(tmp_path, "docs/zh/a.md", "# A\n\nmore\n")
    _commit_at(tmp_path, "2026-02-01T00:00:00", "translate")

    report = check(tmp_path, compare_structure=False)
    assert [f for f in report.findings if f.kind == "stale"] == []


def test_a_bulk_generated_locale_is_reported_as_uninformative(tmp_path: Path):
    """Every page sharing one timestamp means per-file staleness cannot say anything."""
    make_repo(
        tmp_path,
        {
            "docs/a.md": "# A\n",
            "docs/b.md": "# B\n",
            "docs/zh/a.md": "# A\n",
            "docs/zh/b.md": "# B\n",
        },
    )
    _git(tmp_path, "init", "-q")
    _commit_at(tmp_path, "2026-01-01T00:00:00", "everything at once")

    report = check(tmp_path, compare_structure=False)
    assert any("bulk-generated" in n for n in report.notes)
    assert [f for f in report.findings if f.kind == "stale"] == []


def test_a_non_git_directory_skips_staleness_with_a_note(tmp_path: Path):
    make_repo(tmp_path, {"docs/a.md": "# A\n", "docs/zh/a.md": "# A\n"})
    report = check(tmp_path, compare_structure=False)
    assert any("not a git repository" in n for n in report.notes)
    assert report.staleness_available is False


# --- cli -----------------------------------------------------------------------


def test_exit_code_is_zero_when_nothing_drifts(tmp_path: Path):
    make_repo(tmp_path, {"docs/a.md": "# A\n", "docs/zh/a.md": "# A\n"})
    assert main([str(tmp_path), "--no-structure", "--quiet-notes"]) == 0


def test_exit_code_is_one_when_something_drifts(tmp_path: Path):
    make_repo(tmp_path, {"docs/a.md": "# A\n", "docs/b.md": "# B\n", "docs/zh/a.md": "# A\n"})
    assert main([str(tmp_path), "--no-structure", "--quiet-notes"]) == 1


def test_json_output_is_parseable_and_complete(tmp_path: Path, capsys):
    make_repo(tmp_path, {"docs/a.md": "# A\n", "docs/b.md": "# B\n", "docs/zh/a.md": "# A\n"})
    main([str(tmp_path), "--no-structure", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert payload["source_pages"] == 2
    assert payload["locales"] == {"zh": 1}
    assert payload["counts"]["missing"] == 1
    assert payload["findings"][0]["kind"] == "missing"
    assert payload["findings"][0]["locale"] == "zh"


def test_a_missing_path_is_a_usage_error(tmp_path: Path):
    assert main([str(tmp_path / "nope")]) == 2


def test_locale_filter_limits_what_is_checked(tmp_path: Path):
    make_repo(
        tmp_path,
        {
            "docs/a.md": "# A\n",
            "docs/zh/a.md": "# A\n",
            "docs/ja/gone.md": "# Gone\n",
        },
    )
    assert main([str(tmp_path), "--no-structure", "--quiet-notes", "--locale", "zh"]) == 0


# --- named missing sections ----------------------------------------------------


def test_missing_sections_are_named_not_counted(tmp_path: Path):
    """The shape this was built for: an English source and a translation that
    carries ``{#anchor}`` ids, which are language-independent and therefore the
    key the comparison can actually use."""
    source = (
        "# Sandbox clients\n\n"
        "## Decision guide\n\n"
        "### Upgrade Docker storage mounts\n\n"
        "## External providers\n"
    )
    translated = "# 沙箱客户端\n\n## 决策指南 {#decision-guide}\n"
    make_repo(tmp_path, {"docs/a.md": source, "docs/zh/a.md": translated})

    report = check(tmp_path)
    detail = next(f.detail for f in report.findings if f.kind == "structure")
    assert "### Upgrade Docker storage mounts" in detail
    assert "## External providers" in detail
    assert "headings" not in detail


def test_a_translation_without_anchors_falls_back_to_a_count(tmp_path: Path):
    """Non-Latin text with no anchor slugs to the empty string, so identity
    matching would call every heading missing. A count is weaker and honest."""
    source = "# One\n\n## Two\n\n## Three\n\n## Four\n"
    translated = "# 一\n\n## 二\n"
    make_repo(tmp_path, {"docs/a.md": source, "docs/zh/a.md": translated})

    report = check(tmp_path)
    detail = next(f.detail for f in report.findings if f.kind == "structure")
    assert "headings" in detail
    assert "missing section" not in detail


def test_headings_inside_fences_are_not_sections(tmp_path: Path):
    fenced = write(
        tmp_path,
        "a.md",
        "# Title\n\n```yaml\n# not a section\n```\n",
    )
    identities = [identity for _, identity, _ in heading_identities(fenced)]
    assert identities == ["title"]


# --- locale detection beyond the two-letter form -------------------------------


def test_a_three_letter_code_is_a_locale_only_when_it_mirrors_the_source(tmp_path: Path):
    """`tlh` is a language; `api` is a directory. The name alone cannot say."""
    make_repo(
        tmp_path,
        {
            "docs/guide.md": "# A\n",
            "docs/tlh/guide.md": "# A\n",   # mirrors the source: a locale
            "docs/sdk/other.md": "# A\n",   # does not mirror it: content
        },
    )
    by_locale, source, _ = discover(tmp_path / "docs")
    assert "tlh" in by_locale
    assert "sdk" not in by_locale
    assert "sdk/other.md" in source


def test_a_generated_directory_is_excluded_before_it_is_classified(tmp_path: Path):
    """`ref/` mirrors the source filenames, so it looks exactly like a translation."""
    make_repo(
        tmp_path,
        {
            "docs/guide.md": "# A\n",
            "docs/ref/guide.md": "# A\n",
            "docs/zh/guide.md": "# A\n",
        },
    )
    by_locale, source, excluded = discover(tmp_path / "docs")
    assert set(by_locale) == {"zh"}
    assert source == {"guide.md"}
    assert excluded == 1


def test_a_locale_page_translating_a_root_file_is_not_an_orphan(tmp_path: Path):
    """docs/zh/README.md usually translates the repository README, not a docs page."""
    write(tmp_path, "README.md", "# Project\n")
    make_repo(tmp_path, {"docs/a.md": "# A\n", "docs/zh/a.md": "# A\n", "docs/zh/README.md": "# 项目\n"})
    report = check(tmp_path, compare_structure=False)
    assert [f for f in report.findings if f.kind == "orphan"] == []


def test_a_nested_locale_page_with_no_source_is_still_an_orphan(tmp_path: Path):
    make_repo(tmp_path, {"docs/a.md": "# A\n", "docs/zh/gone/x.md": "# Gone\n"})
    report = check(tmp_path, compare_structure=False)
    assert ("orphan", "zh", "gone/x.md") in kinds(report)


def test_latin_words_inside_a_foreign_heading_do_not_enable_identity_matching(tmp_path: Path):
    """`## مراقبة Grafana` slugs to `grafana`, which will never match the source."""
    # Counts differ by two, so the fallback has something to say; the point is
    # that it does not name sections, because the translation has no anchors.
    source = (
        "# Title\n\n## Metrics with Grafana\n\n## Deployment\n"
        "\n## Storage\n\n## Networking\n"
    )
    translated = "# 标题\n\n## مراقبة Grafana\n\n## النشر\n"
    make_repo(tmp_path, {"docs/a.md": source, "docs/zh/a.md": translated})

    report = check(tmp_path)
    details = [f.detail for f in report.findings if f.kind == "structure"]
    # Falls back to a count rather than naming sections that are present.
    assert details
    assert all("missing section" not in d for d in details)


def test_a_two_letter_content_directory_is_not_a_locale(tmp_path: Path):
    """`ui`, `js` and `go` match the locale pattern exactly as `zh` and `ja` do.

    Treating one as a locale makes every source page look untranslated: on
    pydantic-ai, `docs/ui/` produced 308 findings, all wrong.
    """
    make_repo(
        tmp_path,
        {
            "docs/guide.md": "# A\n",
            "docs/ui/button.md": "# A\n",
            "docs/js/client.md": "# A\n",
            "docs/go/server.md": "# A\n",
            "docs/zh/guide.md": "# A\n",
        },
    )
    by_locale, source, _ = discover(tmp_path / "docs")
    assert set(by_locale) == {"zh"}
    assert {"ui/button.md", "js/client.md", "go/server.md"} <= source


def test_a_regional_code_is_matched_on_its_language_part(tmp_path: Path):
    make_repo(
        tmp_path,
        {"docs/a.md": "# A\n", "docs/pt-BR/a.md": "# A\n", "docs/xx-YY/a.md": "# A\n"},
    )
    by_locale, source, _ = discover(tmp_path / "docs")
    assert "pt-BR" in by_locale
    # `xx` is not a language code, so the regional directory is content.
    assert "xx-YY" not in by_locale
    assert "xx-YY/a.md" in source
