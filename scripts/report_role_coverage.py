"""Role skill coverage report (M5.3 Phase B1).

Answers the question M5.3's first acceptance criterion asks -- "every active role has an
explicit coverage status" -- from the database rather than from a document, so the answer
cannot go stale.

Read-only. This script opens a session, runs SELECTs and prints; it writes nothing, takes no
`--apply` flag, and makes no network request of any kind. It is safe to run against any
database the caller can already read.

Usage
-----
    python -m scripts.report_role_coverage
    python -m scripts.report_role_coverage --all            # include deprecated / not_a_role
    python -m scripts.report_role_coverage --gaps           # only roles that fall short
    python -m scripts.report_role_coverage --no-resources   # weights only, much faster
    python -m scripts.report_role_coverage --format csv

Exit status is 0 whatever the coverage is. A thin catalogue is a content fact, not a program
error, and making this script fail on it would turn a measurement into a broken build.
`--strict` is available for CI, and fails *only* on structural integrity faults -- a role
reading a version that has no rows -- which genuinely are defects.
"""

import argparse
import csv
import sys
from typing import List, Sequence

from app.database.session import SessionLocal
from app.services import role_coverage
from app.services.role_coverage import RoleCoverage

_COVERAGE_LABEL = {
    role_coverage.COVERAGE_CURATED: "curated",
    role_coverage.COVERAGE_SEEDED: "seeded",
    role_coverage.COVERAGE_LEGACY: "legacy-table",
    role_coverage.COVERAGE_NONE: "NONE",
}


def _parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Report role skill coverage.")
    parser.add_argument(
        "--all",
        action="store_true",
        help="include deprecated duplicates and not_a_role rows, not just selectable roles",
    )
    parser.add_argument(
        "--gaps",
        action="store_true",
        help="list only roles that are unmeasurable, have no resources, or hold unused curation",
    )
    parser.add_argument(
        "--no-resources",
        action="store_true",
        help="skip learning-resource availability (weights only)",
    )
    parser.add_argument("--format", choices=("text", "csv"), default="text")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="exit non-zero if any structural integrity fault is found (for CI)",
    )
    return parser.parse_args(argv)


def _is_gap(item: RoleCoverage, *, resources_measured: bool) -> bool:
    if not item.is_measurable or item.has_unused_curation:
        return True
    # With resources unmeasured, `is_learning_ready` is False for every role because the lists
    # are empty by construction. Treating that as a gap would report all 67 roles as failing a
    # check that was never run.
    return resources_measured and not item.is_learning_ready


def _print_text(
    report: List[RoleCoverage],
    summary: role_coverage.CoverageSummary,
    *,
    resources_measured: bool,
) -> None:
    print("=" * 78)
    print("ROLE SKILL COVERAGE")
    print("=" * 78)
    for item in report:
        flags = []
        if item.has_unused_curation:
            flags.append(f"UNUSED v{max(item.available_versions)}")
        if resources_measured and item.is_measurable and not item.is_learning_ready:
            flags.append("NO RESOURCES")
        if item.canonical_role_id is not None:
            flags.append(f"-> role {item.canonical_role_id}")
        suffix = f"   [{'; '.join(flags)}]" if flags else ""
        print(
            f"  {item.role_id:>3}  {item.role_name:<30} "
            f"{_COVERAGE_LABEL.get(item.coverage, item.coverage):<12} "
            f"v{item.active_version}  {item.weight_count:>2} skills"
            f"{suffix}"
        )
        if item.unresourced_skills:
            print(f"        no resource for: {', '.join(item.unresourced_skills)}")

    print()
    print("-" * 78)
    print(f"  roles reported            : {summary.total_roles}")
    print(f"  selectable                : {summary.selectable_roles}")
    print(f"  measurable (has weights)  : {summary.measurable}")
    print(f"  NOT measurable            : {summary.unmeasurable}")
    if resources_measured:
        print(f"  learning-ready (has both) : {summary.learning_ready}")
        print(f"  NOT learning-ready        : {summary.not_learning_ready}")
    else:
        # Say it was not measured rather than print a zero that reads like a finding.
        print("  learning-ready (has both) : not measured (--no-resources)")
    print(f"  holding unused curation   : {summary.with_unused_curation}")
    print("  by coverage               : " + ", ".join(
        f"{_COVERAGE_LABEL.get(status, status)}={count}"
        for status, count in summary.by_coverage.items()
    ))


def _print_csv(report: List[RoleCoverage]) -> None:
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(
        [
            "role_id",
            "role_name",
            "role_status",
            "canonical_role_id",
            "coverage",
            "active_version",
            "available_versions",
            "weight_count",
            "measurable",
            "learning_ready",
            "unused_curation",
            "unresourced_skills",
        ]
    )
    for item in report:
        writer.writerow(
            [
                item.role_id,
                item.role_name,
                item.role_status,
                item.canonical_role_id if item.canonical_role_id is not None else "",
                item.coverage,
                item.active_version,
                " ".join(str(v) for v in item.available_versions),
                item.weight_count,
                int(item.is_measurable),
                int(item.is_learning_ready),
                int(item.has_unused_curation),
                "; ".join(item.unresourced_skills),
            ]
        )


def main(argv: Sequence[str]) -> int:
    args = _parse_args(argv)
    db = SessionLocal()
    try:
        include_resources = not args.no_resources
        if args.all:
            report = role_coverage.full_coverage(db, include_resources=include_resources)
        else:
            report = role_coverage.selectable_coverage(db, include_resources=include_resources)
        # Summarise before filtering: a report of only the gaps must still state the totals it
        # was drawn from, or "12 roles have no resources" reads as the whole picture.
        summary = role_coverage.summarise(report, total_roles=len(report))
        shown = (
            [item for item in report if _is_gap(item, resources_measured=include_resources)]
            if args.gaps
            else report
        )

        if args.format == "csv":
            _print_csv(shown)
        else:
            _print_text(shown, summary, resources_measured=include_resources)

        problems = role_coverage.integrity_problems(db)
        if problems:
            print(file=sys.stderr)
            print("INTEGRITY FAULTS:", file=sys.stderr)
            for problem in problems:
                print(f"  - {problem}", file=sys.stderr)
            if args.strict:
                return 1
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
