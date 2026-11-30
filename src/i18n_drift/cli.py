"""Command line entry point."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .core import DEFAULT_EXCLUDE, Report, check

EXIT_OK = 0
EXIT_DRIFT = 1
EXIT_USAGE = 2


def _parse_exclude(values: list[str] | None) -> tuple[str, ...]:
    if not values:
        return DEFAULT_EXCLUDE
    out: list[str] = []
    for value in values:
        for part in value.split(","):
            part = part.strip()
            if part:
                out.append(part)
    return tuple(out) or DEFAULT_EXCLUDE


def _render_text(report: Report, *, show_notes: bool) -> str:
    lines: list[str] = []
    locales = ", ".join(f"{name} ({n})" for name, n in report.locales.items()) or "none"
    lines.append(f"source pages: {report.source_pages}   locales: {locales}")
    if report.excluded:
        lines.append(f"excluded as generated: {report.excluded} pages")

    if not report.findings:
        lines.append("")
        lines.append("no drift found")
    else:
        lines.append("")
        for kind in ("missing", "orphan", "stale", "structure"):
            group = [f for f in report.findings if f.kind == kind]
            if not group:
                continue
            lines.append(f"{kind} ({len(group)}):")
            for finding in group:
                where = f"{finding.locale}/{finding.path}" if finding.locale else finding.path
                lines.append(f"  {where}")
                lines.append(f"      {finding.detail}")
            lines.append("")

    if show_notes and report.notes:
        lines.append("notes:")
        for note in report.notes:
            lines.append(f"  - {note}")
    return "\n".join(lines).rstrip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="i18n-drift",
        description="Find translated documentation that has fallen behind its source language.",
    )
    parser.add_argument(
        "path",
        nargs="?",
        default=".",
        help="repository root (default: current directory)",
    )
    parser.add_argument(
        "--docs-dir",
        default="docs",
        help="documentation directory inside the repository (default: docs)",
    )
    parser.add_argument(
        "--locale",
        action="append",
        metavar="LANG",
        help="only check these locales; repeatable (default: every locale directory found)",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        metavar="SUBSTRING",
        help=(
            "skip pages whose path contains this substring; repeatable, or comma separated. "
            "Replaces the default set of generated-content patterns."
        ),
    )
    parser.add_argument(
        "--no-structure",
        action="store_true",
        help="skip the heading and code-fence comparison",
    )
    parser.add_argument("--json", action="store_true", help="emit JSON instead of text")
    parser.add_argument(
        "--quiet-notes",
        action="store_true",
        help="do not print the notes about what could not be measured",
    )
    args = parser.parse_args(argv)

    repo = Path(args.path).resolve()
    if not repo.is_dir():
        print(f"i18n-drift: {repo} is not a directory", file=sys.stderr)
        return EXIT_USAGE

    report = check(
        repo,
        docs_dir=args.docs_dir,
        exclude=_parse_exclude(args.exclude),
        locales=tuple(args.locale) if args.locale else None,
        compare_structure=not args.no_structure,
    )

    if args.json:
        payload = {
            "docs_root": report.docs_root,
            "source_pages": report.source_pages,
            "locales": report.locales,
            "excluded": report.excluded,
            "staleness_available": report.staleness_available,
            "findings": [f.as_dict() for f in report.findings],
            "counts": {
                kind: report.count(kind)
                for kind in ("missing", "orphan", "stale", "structure")
            },
            "notes": report.notes,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(_render_text(report, show_notes=not args.quiet_notes))

    return EXIT_DRIFT if report.has_findings else EXIT_OK


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
