"""Find translated documentation that has fallen behind its source language.

The problem this solves is not "translate my docs". It is the quieter one: a
project publishes docs in several languages, the English source keeps moving,
and nothing tells anyone which translations are now wrong. The result is a
translated page that confidently describes behaviour that no longer exists, and
no signal that it does.

Three things make this harder than a directory diff, and each one shapes the
design here:

*Generated pages are not prose.* A repository with 286 source pages may have 248
of them under ``ref/``, generated from docstrings. Those are not translated on
purpose. Counting them as missing buries the one page that really is missing, so
exclusion is not a nicety - without it the report is noise.

*Bulk-generated translations have no per-file staleness.* When every locale file
carries the same commit timestamp, comparing "source changed at T1, translation
at T2" says nothing. The tool detects that case and says so, instead of printing
a table of identical dates.

*A translation can be present, current, and still wrong.* Structural comparison
- heading and code-fence counts - catches a translation that was written once
and never revisited, without needing to understand either language.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

# A locale directory is two lowercase letters, optionally with a region or a
# script suffix: zh, zh-CN, pt-BR, sr-Latn, zh-Hans-CN.
_LOCALE_RE = re.compile(r"^[a-z]{2}(?:[-_](?:[A-Za-z]{2,4}|[A-Z][a-z]{3})){0,2}$")

# Language codes that actually get used for documentation. The pattern above
# cannot tell `zh` from `ui`, `js` or `go`, and a real repository with docs/ui/
# made the tool report every source page as untranslated - 308 findings on
# pydantic-ai, all wrong. A curated list is auditable; a heuristic over two-letter
# names is not.
_KNOWN_LOCALE_CODES = frozenset(
    """
    ar bg bn ca cs cy da de el en eo es et eu fa fi fil fr ga gl gu he hi hr hu
    hy id is it ja ka kk km kn ko lt lv mk ml mn mr ms my ne nl no pa pl ps pt
    ro ru si sk sl sq sr sv sw ta te th tl tr uk ur uz vi zh zu
    """.split()
)

# Three-letter ISO 639-2 codes, which is where a language like Klingon lives.
_KNOWN_LOCALE_CODES_3 = frozenset("tlh haw yue nan".split())

# Content that is generated rather than written, and therefore never translated.
# A repo can override this, but the default has to be useful or the first run
# reports hundreds of false positives and nobody runs it twice.
DEFAULT_EXCLUDE = (
    "ref/",
    "reference/",
    "api/",
    "_generated/",
    "generated/",
    "changelog",
    "CHANGELOG",
)

DOC_SUFFIXES = (".md", ".mdx", ".markdown", ".rst")


@dataclass(frozen=True)
class Page:
    """One documentation page, identified by its path relative to the docs root."""

    path: str
    locale: str | None  # None for the source language

    @property
    def is_source(self) -> bool:
        return self.locale is None


@dataclass
class Finding:
    """One thing that is wrong, or worth knowing, about one page."""

    kind: str
    """missing, orphan, stale, or structure."""

    path: str
    locale: str | None
    detail: str

    def as_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "path": self.path,
            "locale": self.locale,
            "detail": self.detail,
        }


@dataclass
class Report:
    """Everything the checker found, plus what it could and could not measure."""

    docs_root: str
    source_pages: int = 0
    locales: dict[str, int] = field(default_factory=dict)
    excluded: int = 0
    findings: list[Finding] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    staleness_available: bool = False

    def count(self, kind: str) -> int:
        return sum(1 for f in self.findings if f.kind == kind)

    @property
    def has_findings(self) -> bool:
        return bool(self.findings)


def _is_excluded(rel_path: str, patterns: tuple[str, ...]) -> bool:
    lowered = rel_path.lower()
    return any(p.lower() in lowered for p in patterns)


def _split_locale(rel_path: str) -> tuple[str | None, str]:
    """Split ``zh-CN/guide/x.md`` into ``("zh-CN", "guide/x.md")``."""
    head, sep, tail = rel_path.partition("/")
    if sep and _LOCALE_RE.match(head):
        return head, tail
    return None, rel_path


def _looks_like_locale(name: str) -> bool:
    """A known language code, optionally with a region: ``zh``, ``zh-CN``, ``pt-BR``.

    The bare pattern is not enough: ``ui``, ``js``, ``go`` and ``db`` match it
    exactly as well as ``zh`` and ``ja`` do, and treating a content directory as a
    locale makes every source page look untranslated.
    """
    if not _LOCALE_RE.match(name):
        return False
    return name.split("-")[0].split("_")[0].lower() in _KNOWN_LOCALE_CODES


def _could_be_locale_code(name: str) -> bool:
    """Three lowercase letters: an ISO 639-2 code such as ``tlh``, but also ``api``."""
    return bool(re.fullmatch(r"[a-z]{3}", name))


def discover(
    docs_root: Path,
    *,
    exclude: tuple[str, ...] = DEFAULT_EXCLUDE,
    locales: tuple[str, ...] | None = None,
) -> tuple[dict[str, set[str]], set[str], int]:
    """Walk the docs tree and separate source pages from translated ones.

    Returns ``(by_locale, source_paths, excluded_count)`` where ``by_locale`` maps
    a locale name to the set of page paths that exist under it.

    A directory is treated as a locale on two different signals, because the name
    alone is not enough in either direction. ``zh`` and ``pt-BR`` are unambiguous.
    A three-letter code such as ``tlh`` is also a locale but looks exactly like a
    content directory such as ``api`` or ``cli``, so it only counts when one of its
    files also exists at the docs root - a translation mirrors the source tree,
    an ordinary subdirectory does not.
    """
    all_files: list[str] = []
    for dirpath, dirnames, filenames in os.walk(docs_root):
        dirnames.sort()
        for name in sorted(filenames):
            if not name.lower().endswith(DOC_SUFFIXES):
                continue
            full = Path(dirpath) / name
            all_files.append(full.relative_to(docs_root).as_posix())

    root_files = {path for path in all_files if "/" not in path}

    by_first: dict[str, list[str]] = {}
    for path in all_files:
        head, sep, tail = path.partition("/")
        if sep:
            by_first.setdefault(head, []).append(tail)

    by_locale: dict[str, set[str]] = {}
    source: set[str] = set()
    excluded = 0

    def classify(directory: str, inner: list[str]) -> str:
        """Return ``locale``, ``source`` or ``skip`` for one top-level directory."""
        bare = re.split(r"[-_]", directory)[0].lower()
        looks = _looks_like_locale(directory) or bare in _KNOWN_LOCALE_CODES_3
        maybe = _could_be_locale_code(directory) and any(path in root_files for path in inner)
        if locales is not None:
            if directory in locales:
                return "locale"
            # A directory that would have been a locale but was not asked for is
            # skipped, not reclassified as source: treating docs/ja/x.md as a
            # source page would report it as missing from docs/zh/.
            return "skip" if (looks or maybe) else "source"
        return "locale" if (looks or maybe) else "source"

    for path in sorted(root_files):
        if _is_excluded(path, exclude):
            excluded += 1
            continue
        source.add(path)

    for directory, inner in sorted(by_first.items()):
        if _is_excluded(directory + "/", exclude):
            # Generated trees such as `ref/` mirror the source filenames, which
            # would otherwise make them look exactly like a translation.
            excluded += len(inner)
            continue
        kind = classify(directory, inner)
        if kind == "skip":
            continue
        if kind == "source":
            # An ordinary subdirectory: its pages are source content, and keep
            # their prefix so they still compare against the same path in a
            # locale that has translated them.
            for path in inner:
                full = f"{directory}/{path}"
                if _is_excluded(full, exclude):
                    excluded += 1
                    continue
                source.add(full)
            continue
        for path in inner:
            if _is_excluded(path, exclude):
                excluded += 1
                continue
            by_locale.setdefault(directory, set()).add(path)

    return by_locale, source, excluded


def heading_identities(path: Path) -> list[tuple[int, str, str]]:
    """Return (level, identity, source text) for each heading outside a code fence.

    The identity is what survives translation. Translations in the wild carry an
    explicit ``{#anchor}`` on each heading, which is language-independent; when it
    is absent the English slug is used, so a source heading still matches a
    translation that has neither. Comparing identities rather than counts is what
    turns "11 versus 9" into "these two sections are missing"."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    out: list[tuple[int, str, str]] = []
    in_fence = False
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = re.match(r"^(#{1,6})\s+(.*)$", line)
        if not match:
            continue
        level = len(match.group(1))
        heading = match.group(2).strip()
        anchor_match = re.search(r"\{#([A-Za-z0-9_-]+)\}\s*$", heading)
        if anchor_match:
            identity = anchor_match.group(1)
            text_part = heading[: anchor_match.start()].strip()
        else:
            identity = _slug(heading)
            text_part = heading
        out.append((level, identity, text_part))
    return out


def _slug(text: str) -> str:
    """Lowercase, drop punctuation, spaces to dashes - the usual anchor form.

    Underscores are kept: they survive into the anchors these generators emit
    (``when-to-use-input_type``), so stripping them would make every heading whose
    text contains an identifier look missing.
    """
    lowered = text.strip().lower()
    lowered = re.sub(r"[^a-z0-9\s_-]", "", lowered)
    return re.sub(r"[\s]+", "-", lowered).strip("-")


def _all_headings_anchored(path: Path) -> bool:
    """Whether every heading below the title carries an explicit ``{#anchor}``.

    This is the gate for identity matching. Without it, a translation that uses
    no anchors still produces a slug from the Latin words inside a non-Latin
    heading - ``## مراقبة المقاييس باستخدام Grafana`` slugs to ``grafana`` - which
    is a real string that will never match the source's
    ``metrics-monitoring-with-grafana``, so every such section would be reported
    missing.
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    in_fence = False
    saw_heading = False
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = re.match(r"^(#{1,6})\s+(.*)$", line)
        if not match or len(match.group(1)) < 2:
            continue
        saw_heading = True
        if not re.search(r"\{#[A-Za-z0-9_-]+\}\s*$", match.group(2)):
            return False
    return saw_heading


def missing_headings(source: Path, translation: Path) -> list[str]:
    """Headings the source has and the translation does not, by identity.

    Returns the source text of each missing heading, so a report can name the
    section instead of reporting a count difference the reader has to chase.

    Two limits, both deliberate:

    * Only headings below the page title are compared. A title carries no anchor
      and its text differs by language, so it can never be matched by identity;
      the count comparison covers it instead.
    * Nothing is claimed unless every heading below the title in the translation
      carries an explicit ``{#anchor}``. A translation that uses none still
      slugs the Latin words inside its headings, and matching against those
      would name sections that are present. Falling back to a count is weaker
      but cannot name the wrong section.
    """
    if not _all_headings_anchored(translation):
        return []
    translated = {
        identity
        for level, identity, _ in heading_identities(translation)
        if level >= 2 and identity
    }
    # A generator disambiguates two headings with the same slug by appending a
    # counter, so a page with both "# Concepts" and "## Concepts" emits
    # `{#concepts}` and `{#concepts_1}`. Matching the bare slug against that set
    # would report the second one missing on every page that repeats a word.
    out: list[str] = []
    for level, identity, text in heading_identities(source):
        if level < 2 or not identity:
            continue
        if identity in translated:
            continue
        if any(entry.startswith(identity + "_") and entry[len(identity) + 1 :].isdigit() for entry in translated):
            continue
        out.append("#" * level + " " + text)
    return out


def structural_fingerprint(path: Path) -> tuple[int, int, int]:
    """Count headings, code fences and links, which should survive translation.

    A translator keeps the structure and changes the words, so a large mismatch
    means the translation predates a restructure of the source. Counts rather
    than content, because the tool cannot read the language.
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return (0, 0, 0)
    headings = 0
    fences = 0
    links = 0
    in_fence = False
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("```"):
            fences += 1
            in_fence = not in_fence
            continue
        if in_fence:
            # A comment inside a YAML or shell block starts with `#` and is not
            # a heading; counting it made the comparison depend on code samples
            # rather than on document structure.
            continue
        if re.match(r"^#{1,6}\s", line):
            headings += 1
        links += len(re.findall(r"\]\([^)]+\)", line))
    return (headings, fences, links)


def last_commit_times(repo: Path, paths: list[str]) -> dict[str, int]:
    """Map each repo-relative path to the unix time of its most recent commit.

    Uses one ``git log`` invocation for the whole set: a per-file call on a docs
    tree of a few hundred pages is slow enough that people stop running it.
    Paths git does not know about are simply absent from the result.
    """
    if not paths:
        return {}
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "log", "--format=%ct", "--name-only", "--", *paths],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if out.returncode != 0:
        return {}

    times: dict[str, int] = {}
    current: int | None = None
    for raw in out.stdout.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.isdigit():
            current = int(line)
            continue
        if current is not None and line not in times:
            # `git log` walks newest first, so the first time a path appears is
            # its most recent commit.
            times[line] = current
    return times


def is_git_repo(path: Path) -> bool:
    try:
        out = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return out.returncode == 0 and out.stdout.strip() == "true"


def _exists_at_repo_root(repo: Path, relative_path: str) -> bool:
    """Whether a translated page's source sits at the repository root instead.

    Only top-level paths are checked: a nested path would have to mirror the docs
    tree, which is what the docs-root comparison already covers.
    """
    if "/" in relative_path:
        return False
    return (repo / relative_path).is_file()


def check(
    repo: Path,
    *,
    docs_dir: str = "docs",
    exclude: tuple[str, ...] = DEFAULT_EXCLUDE,
    locales: tuple[str, ...] | None = None,
    compare_structure: bool = True,
) -> Report:
    """Compare every locale against the source language and collect the drift."""
    docs_root = repo / docs_dir
    report = Report(docs_root=docs_dir)

    if not docs_root.is_dir():
        report.notes.append(f"no documentation directory at {docs_dir!r}")
        return report

    by_locale, source, excluded = discover(docs_root, exclude=exclude, locales=locales)
    report.source_pages = len(source)
    report.excluded = excluded
    report.locales = {name: len(pages) for name, pages in sorted(by_locale.items())}

    if not by_locale:
        report.notes.append("no locale directories found next to the source pages")
        return report

    for locale, pages in sorted(by_locale.items()):
        for path in sorted(source - pages):
            report.findings.append(
                Finding(
                    kind="missing",
                    path=path,
                    locale=locale,
                    detail="source page has no translation",
                )
            )
        for path in sorted(pages - source):
            if _exists_at_repo_root(repo, path):
                # docs/zh-CN/README.md translating the repository README is a
                # common shape; the source lives outside the docs tree, so this
                # is not an orphan and calling it one is noise.
                continue
            report.findings.append(
                Finding(
                    kind="orphan",
                    path=path,
                    locale=locale,
                    detail="translation has no source page; the source was renamed or removed",
                )
            )

    if compare_structure:
        for locale, pages in sorted(by_locale.items()):
            for path in sorted(source & pages):
                src_fp = structural_fingerprint(docs_root / path)
                loc_fp = structural_fingerprint(docs_root / locale / path)
                if src_fp == (0, 0, 0) and loc_fp == (0, 0, 0):
                    continue
                # A named section is the useful report; a count difference is the
                # fallback for a translation that carries no anchors, where the
                # headings cannot be matched up by identity at all.
                missing = missing_headings(docs_root / path, docs_root / locale / path)
                if missing:
                    listed = ", ".join(missing[:4])
                    more = f" (+{len(missing) - 4} more)" if len(missing) > 4 else ""
                    report.findings.append(
                        Finding(
                            kind="structure",
                            path=path,
                            locale=locale,
                            detail=f"missing section(s): {listed}{more}",
                        )
                    )
                elif abs(src_fp[0] - loc_fp[0]) >= 2 or abs(src_fp[1] - loc_fp[1]) >= 4:
                    report.findings.append(
                        Finding(
                            kind="structure",
                            path=path,
                            locale=locale,
                            detail=(
                                f"source has {src_fp[0]} headings / {src_fp[1]} fences, "
                                f"translation has {loc_fp[0]} / {loc_fp[1]}"
                            ),
                        )
                    )

    _add_staleness(repo, docs_root, by_locale, source, report)
    return report


def _add_staleness(
    repo: Path,
    docs_root: Path,
    by_locale: dict[str, set[str]],
    source: set[str],
    report: Report,
) -> None:
    """Flag translations whose source moved after they were last touched.

    Skipped, with an explanation, when the timestamps cannot distinguish
    anything: a repository that generates every locale in one commit gives all
    of them the same time, and a table of identical dates is worse than silence.
    """
    if not is_git_repo(repo):
        report.notes.append("not a git repository; skipped staleness comparison")
        return

    wanted = [f"{report.docs_root}/{p}" for p in source]
    for locale, pages in by_locale.items():
        wanted.extend(f"{report.docs_root}/{locale}/{p}" for p in pages)

    times = last_commit_times(repo, wanted)
    if not times:
        report.notes.append("git returned no history for these paths; skipped staleness")
        return

    report.staleness_available = True
    for locale, pages in sorted(by_locale.items()):
        distinct = {times[f"{report.docs_root}/{locale}/{p}"] for p in pages if f"{report.docs_root}/{locale}/{p}" in times}
        if len(distinct) <= 1 and len(pages) > 1:
            report.notes.append(
                f"{locale}: every page carries the same commit time, so this locale looks "
                "bulk-generated; per-file staleness is not informative for it"
            )
            continue
        for path in sorted(source & pages):
            src_time = times.get(f"{report.docs_root}/{path}")
            loc_time = times.get(f"{report.docs_root}/{locale}/{path}")
            if src_time is None or loc_time is None:
                continue
            if src_time > loc_time:
                report.findings.append(
                    Finding(
                        kind="stale",
                        path=path,
                        locale=locale,
                        detail=(
                            f"source changed {_human_delta(src_time - loc_time)} "
                            "after this translation"
                        ),
                    )
                )


def _human_delta(seconds: int) -> str:
    days = seconds // 86400
    if days >= 1:
        return f"{days}d"
    hours = seconds // 3600
    if hours >= 1:
        return f"{hours}h"
    return f"{seconds}s"
