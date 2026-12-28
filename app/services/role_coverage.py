"""Role skill coverage -- an explicit, measurable status for every role (M5.3 Phase B1).

M5.1 built a versioned weight table and curated a version 2 for thirteen roles, then
deliberately left every role pointing at version 1 so that "curation is inert until a role is
explicitly promoted". The promotion itself was never built: nothing in the application, in
`scripts/`, or in any migration ever wrote `Role.active_weight_version`. Eighty-one curated
weights were therefore unreachable by construction. Migration `b7c2f9e41d83` promotes them;
this module is how anyone can see what that did, and what is still missing.

**Why a report rather than a flag on the role.** A stored `coverage_status` column would be a
second source of truth that drifts the moment a weight row is added, removed or re-versioned.
Coverage is a function of the data, so it is computed from the data -- the same reasoning
`role_identity.is_measurable` already applies ("deliberately asks the data rather than trusting
a flag").

**Why resource availability is part of coverage.** A role whose weights resolve but whose
skills have nothing curated to learn from is not covered in any sense a student would
recognise: the screen still comes up empty. Reporting weights alone would let the project
congratulate itself on a number the product does not deliver. The resource half is measured by
calling `learning_resources.resources_for_role` -- the production path, not a reimplementation
of it -- so the report cannot claim coverage the student would not actually be shown.
"""

import dataclasses
from typing import Dict, List, Optional, Sequence, Tuple

from sqlalchemy.orm import Session

from app.models.role import ROLE_STATUS_ACTIVE, ROLE_STATUS_NOT_A_ROLE, Role
from app.models.role_skill_weight import RoleSkillWeight
from app.models.role_skill_weight_source import (
    WEIGHT_PROVENANCE_CURATED,
    WEIGHT_PROVENANCE_DERIVED,
    RoleSkillWeightSource,
)

#: How a role's skill requirements came to exist, strongest evidence first. These describe the
#: version the role is *actually reading*, not the best version that happens to exist for it --
#: a role with a curated version 2 that still points at version 1 is `SEEDED`, because seeded
#: weights are what the student is being measured against.
COVERAGE_CURATED = "curated"
COVERAGE_SEEDED = "seeded"
COVERAGE_LEGACY = "legacy"
COVERAGE_NONE = "none"
COVERAGE_STATUSES = (COVERAGE_CURATED, COVERAGE_SEEDED, COVERAGE_LEGACY, COVERAGE_NONE)


@dataclasses.dataclass(frozen=True)
class RoleCoverage:
    """What is actually known about one role's skill requirements."""

    role_id: int
    role_name: str
    role_status: str
    #: The canonical role this one redirects to, when it is a deprecated duplicate.
    canonical_role_id: Optional[int]
    coverage: str
    active_version: int
    weight_count: int
    #: Every version curated for this role, whether or not it is the active one. A role with
    #: `(1, 2)` here and `active_version=1` has curated content it is not using.
    available_versions: Tuple[int, ...]
    #: Weighted skills that have at least one learning resource, and those that have none.
    #: Both empty when the report was built with `include_resources=False`.
    resourced_skills: Tuple[str, ...]
    unresourced_skills: Tuple[str, ...]

    @property
    def is_measurable(self) -> bool:
        """Whether this role can measure a student at all."""
        return self.weight_count > 0

    @property
    def is_learning_ready(self) -> bool:
        """Whether this role can offer a student anything to learn.

        Deliberately stricter than `is_measurable`: weights with no resources behind them
        produce an empty screen, which is the failure this milestone exists to fix.
        """
        return bool(self.resourced_skills)

    @property
    def has_unused_curation(self) -> bool:
        """Whether a curated version exists that this role is not reading."""
        return any(version > self.active_version for version in self.available_versions)


def _versions_by_role(db: Session) -> Dict[int, Dict[int, Tuple[int, str]]]:
    """role_id -> {version: (row_count, strongest_provenance)}, in one query."""
    rows = db.query(
        RoleSkillWeightSource.role_id,
        RoleSkillWeightSource.version,
        RoleSkillWeightSource.provenance,
    ).all()
    tally: Dict[int, Dict[int, Tuple[int, str]]] = {}
    for role_id, version, provenance in rows:
        per_version = tally.setdefault(role_id, {})
        existing = per_version.get(version)
        if existing is None:
            per_version[version] = (1, provenance)
            continue
        count, current = existing
        # A mixed version is not expected -- every migration writes one provenance throughout --
        # but if one ever occurs, the version is reported at its *weakest* row. Rounding the
        # other way would let a single curated row dress up a version that is mostly seeded.
        per_version[version] = (count + 1, _weaker(provenance, current))
    return tally


#: Weakest claim first. A provenance absent from this ordering is treated as the weakest of
#: all, so an unrecognised value can never be reported as curation.
_PROVENANCE_STRENGTH = {WEIGHT_PROVENANCE_DERIVED: 1, WEIGHT_PROVENANCE_CURATED: 2}


def _weaker(left: str, right: str) -> str:
    """The less flattering of two provenances, so a mixed version never over-claims."""
    if left == right:
        return left
    left_rank = _PROVENANCE_STRENGTH.get(left, 0)
    right_rank = _PROVENANCE_STRENGTH.get(right, 0)
    return left if left_rank <= right_rank else right


def _legacy_counts(db: Session) -> Dict[int, int]:
    """role_id -> number of rows in the pre-M5.1 `role_skill_weights` table."""
    counts: Dict[int, int] = {}
    for (role_id,) in db.query(RoleSkillWeight.role_id).all():
        counts[role_id] = counts.get(role_id, 0) + 1
    return counts


def coverage_for_roles(
    db: Session,
    roles: Sequence[Role],
    *,
    include_resources: bool = True,
) -> List[RoleCoverage]:
    """Coverage for the given roles, in the order they were passed."""
    # Both tallies are one query each and are shared across every role, so this stays flat
    # rather than becoming an N+1 behind a 67-row report.
    versions = _versions_by_role(db)
    legacy = _legacy_counts(db)

    report: List[RoleCoverage] = []
    for role in roles:
        per_version = versions.get(role.id, {})
        active_count, active_provenance = per_version.get(role.active_weight_version, (0, ""))

        if active_count:
            coverage = (
                COVERAGE_CURATED if active_provenance == WEIGHT_PROVENANCE_CURATED else COVERAGE_SEEDED
            )
            weight_count = active_count
        elif legacy.get(role.id):
            # `skill_graph.get_versioned_role_skill_weights` falls back to the legacy table when
            # the active version is empty, so a role in that state is genuinely measurable --
            # reported honestly as `legacy` rather than as curation it does not have.
            coverage = COVERAGE_LEGACY
            weight_count = legacy[role.id]
        else:
            coverage = COVERAGE_NONE
            weight_count = 0

        resourced: Tuple[str, ...] = ()
        unresourced: Tuple[str, ...] = ()
        if include_resources and weight_count:
            resourced, unresourced = _resource_split(db, role.id)

        report.append(
            RoleCoverage(
                role_id=role.id,
                role_name=role.name,
                role_status=role.status,
                canonical_role_id=role.canonical_role_id,
                coverage=coverage,
                active_version=role.active_weight_version,
                weight_count=weight_count,
                available_versions=tuple(sorted(per_version)),
                resourced_skills=resourced,
                unresourced_skills=unresourced,
            )
        )
    return report


def _resource_split(db: Session, role_id: int) -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    """(requirement skills with a resource, requirement skills without) for one role.

    Calls the production selection path so the report and the student's screen cannot disagree.

    Both halves are named in the role's *own* requirement vocabulary, never the resource's. A
    resource reached through M5.1's alias table is filed under a different spelling of the same
    canonical skill -- "DBMS" is served by a resource curated as "Databases" -- so reading the
    resourced set off the matched rows would rename the student's requirements to whatever the
    catalogue happened to call them. The resourced set is therefore the requirements minus the
    unresourced ones, which is exactly what `resources_for_role` already decided.
    """
    from app.services import learning_resources, skill_graph

    requirements = skill_graph.get_versioned_role_skill_weights(db, role_id)
    _, unresourced = learning_resources.resources_for_role(db, role_id, per_skill=1)
    missing = set(unresourced)
    resourced = tuple(skill for skill in requirements if skill not in missing)
    return resourced, tuple(unresourced)


def selectable_coverage(db: Session, *, include_resources: bool = True) -> List[RoleCoverage]:
    """Coverage for every role a student can actually choose, by name."""
    roles = db.query(Role).filter(Role.status == ROLE_STATUS_ACTIVE).order_by(Role.name).all()
    return coverage_for_roles(db, roles, include_resources=include_resources)


def full_coverage(db: Session, *, include_resources: bool = True) -> List[RoleCoverage]:
    """Coverage for every role, including deprecated duplicates and `not_a_role` rows."""
    roles = db.query(Role).order_by(Role.id).all()
    return coverage_for_roles(db, roles, include_resources=include_resources)


@dataclasses.dataclass(frozen=True)
class CoverageSummary:
    """The headline numbers, so a regression in coverage is one assertion away."""

    total_roles: int
    selectable_roles: int
    measurable: int
    learning_ready: int
    with_unused_curation: int
    by_coverage: Dict[str, int]

    @property
    def unmeasurable(self) -> int:
        return self.selectable_roles - self.measurable

    @property
    def not_learning_ready(self) -> int:
        return self.selectable_roles - self.learning_ready


def summarise(report: Sequence[RoleCoverage], *, total_roles: Optional[int] = None) -> CoverageSummary:
    """Aggregate a report. `not_a_role` rows are excluded from every ratio: they are categories
    seeded into the table by mistake and were never meant to be measurable, so counting them as
    uncovered would overstate the gap."""
    selectable = [item for item in report if item.role_status == ROLE_STATUS_ACTIVE]
    by_coverage = {status: 0 for status in COVERAGE_STATUSES}
    for item in selectable:
        by_coverage[item.coverage] = by_coverage.get(item.coverage, 0) + 1
    return CoverageSummary(
        total_roles=total_roles if total_roles is not None else len(report),
        selectable_roles=len(selectable),
        measurable=sum(1 for item in selectable if item.is_measurable),
        learning_ready=sum(1 for item in selectable if item.is_learning_ready),
        with_unused_curation=sum(1 for item in selectable if item.has_unused_curation),
        by_coverage=by_coverage,
    )


def integrity_problems(db: Session) -> List[str]:
    """Structural faults that would make a coverage number meaningless, as readable lines.

    The uniqueness of `(role_id, canonical_skill_id, version)` and the foreign keys to
    `roles` and `skill_vocabulary` are enforced by the schema, so this does not re-check them.
    What it checks is what the schema cannot: a role reading a version that was never curated,
    and a `not_a_role` row that somehow carries weights.
    """
    problems: List[str] = []
    versions = _versions_by_role(db)
    legacy = _legacy_counts(db)

    for role in db.query(Role).order_by(Role.id).all():
        per_version = versions.get(role.id, {})
        if per_version and role.active_weight_version not in per_version and not legacy.get(role.id):
            problems.append(
                f"role {role.id} ({role.name!r}) reads version {role.active_weight_version}, "
                f"which has no rows; curated versions are {sorted(per_version)}"
            )
        if role.status == ROLE_STATUS_NOT_A_ROLE and (per_version or legacy.get(role.id)):
            problems.append(
                f"role {role.id} ({role.name!r}) is not_a_role but carries skill weights"
            )
    return problems
