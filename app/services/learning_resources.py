"""M5.2 -- deterministic selection of learning resources.

No model is consulted anywhere in this module. Which resource a student is shown, and in which
order, is decided entirely by stored facts: the publisher tier, the verification state, the
difficulty, and -- where the caller supplies one -- the weight M5.1 recorded for the skill on
the student's target role. That is a deliberate constraint rather than a simplification. A
recommendation whose ordering came from a model could not be explained to the student in terms
they can check, and "why am I being shown this?" is the question this feature exists to answer.

AI is permitted to *phrase* an explanation elsewhere in the product. It is not permitted to
choose the resource, invent a URL, or assert that something was verified. The reasons produced
here are assembled from stored values only.

Personalisation is reported honestly
------------------------------------
`MatchBasis` records what the selection actually knew. A request that names only a skill gets
`SKILL_ONLY` and must not be presented as tailored to anybody; `ROLE_REQUIREMENT` means a
curated weight for the student's own target role took part in the ordering. The distinction is
the same discipline M5.1 applied with `insufficient_data`: the caller is told the strength of
the claim rather than left to assume the strongest one.
"""

import dataclasses
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models.learning_resource import (
    DIFFICULTIES,
    RESOURCE_TYPE_COURSE,
    RESOURCE_TYPE_DOCUMENTATION,
    RESOURCE_TYPE_EXERCISES,
    RESOURCE_TYPE_INTERVIEW_PREP,
    RESOURCE_TYPE_OFFICIAL_TUTORIAL,
    RESOURCE_TYPE_PRACTICE,
    RESOURCE_TYPE_PROJECT,
    RESOURCE_TYPE_VIDEO,
    VERIFICATION_INACTIVE,
    VERIFICATION_LINK_CHECKED,
    LearningResource,
)
from app.services import resource_verification, skill_vocabulary

#: How strongly each basis claims to be about *this* student. Ordered weakest to strongest so a
#: caller can compare them without knowing the string values.
BASIS_SKILL_ONLY = "skill_only"
BASIS_ROLE_REQUIREMENT = "role_requirement"
BASIS_ROADMAP_TASK = "roadmap_task"
BASIS_SKILL_GAP = "skill_gap"
MATCH_BASES = (BASIS_SKILL_ONLY, BASIS_ROLE_REQUIREMENT, BASIS_ROADMAP_TASK, BASIS_SKILL_GAP)

#: Preference between resource types when everything else is equal. Reference material and the
#: publisher's own tutorial come first because they are the least likely to be stale or wrong;
#: practice material comes after, because it is more useful once the concept is in place.
_TYPE_PREFERENCE = (
    RESOURCE_TYPE_OFFICIAL_TUTORIAL,
    RESOURCE_TYPE_DOCUMENTATION,
    RESOURCE_TYPE_COURSE,
    RESOURCE_TYPE_VIDEO,
    RESOURCE_TYPE_PRACTICE,
    RESOURCE_TYPE_EXERCISES,
    RESOURCE_TYPE_PROJECT,
    RESOURCE_TYPE_INTERVIEW_PREP,
)

#: Ordering of difficulty, used to measure distance from the level a student needs.
_DIFFICULTY_ORDER = {name: index for index, name in enumerate(DIFFICULTIES)}

#: A sane page size for a skill's resource list. Deliberately small: the point is to answer
#: "which one should I use", and twenty links answers nothing.
DEFAULT_LIMIT_PER_SKILL = 5
MAX_LIMIT_PER_SKILL = 25


@dataclasses.dataclass(frozen=True)
class ResourceMatch:
    """One recommended resource and the stored facts that put it there."""

    resource: LearningResource
    #: What the selection actually knew about this student. See MATCH_BASES.
    basis: str
    #: Human-readable, assembled from stored values only -- never model output.
    reasons: Tuple[str, ...]
    #: The M5.1 weight for this skill on the role the caller named, when there was one.
    role_weight: Optional[float] = None
    #: The role requirement this resource was selected *for*, as that requirement spells it.
    #:
    #: Not the same string as `resource.skill_name`, and that is the whole point. A resource is
    #: matched either by folded name or by canonical skill id (see `_query_for_skills`), so the
    #: alias table legitimately returns a row curated as "PostgreSQL" for a requirement the role
    #: spells "Databases". A caller grouping matches back onto requirements must group on this
    #: field; grouping on `resource.skill_name` silently loses every alias-matched row and
    #: reports the requirement as unresourced while `unresourced_skills` correctly omits it.
    #:
    #: None on the skill-only and roadmap-task paths, which have no role requirement to name.
    requirement_skill: Optional[str] = None


def _liveness_rank(resource: LearningResource) -> int:
    """A link somebody actually fetched outranks one nobody has. 0 sorts first."""
    return 0 if resource.verification_status == VERIFICATION_LINK_CHECKED else 1


def _type_rank(resource: LearningResource) -> int:
    try:
        return _TYPE_PREFERENCE.index(resource.resource_type)
    except ValueError:
        return len(_TYPE_PREFERENCE)


def _difficulty_distance(resource: LearningResource, target: Optional[str]) -> int:
    """How far a resource sits from the level asked for. 0 when no level was requested, so
    difficulty drops out of the ordering entirely rather than silently preferring 'beginner'."""
    if target is None or target not in _DIFFICULTY_ORDER:
        return 0
    return abs(_DIFFICULTY_ORDER.get(resource.difficulty, 0) - _DIFFICULTY_ORDER[target])


def _sort_key(resource: LearningResource, target_difficulty: Optional[str]):
    """The whole ordering, in one place and fully deterministic.

    `resource.id` is the final tiebreak so that two runs over identical data return identical
    sequences -- a list that reshuffles between requests looks broken and makes pagination lie.
    """
    return (
        _liveness_rank(resource),
        resource_verification.tier_rank(resource.url_host),
        _difficulty_distance(resource, target_difficulty),
        _type_rank(resource),
        resource.id,
    )


def _reasons_for(
    resource: LearningResource,
    *,
    skill_display: str,
    role_name: Optional[str],
    role_weight: Optional[float],
    assessment_type: Optional[str],
    is_gap: bool,
) -> Tuple[str, ...]:
    """Why this resource, in sentences a student can check against the page itself.

    Every clause below is derived from a stored column. Nothing here is generated, and nothing
    claims the resource was reachable unless a check actually recorded that.
    """
    reasons: List[str] = []

    if role_name and role_weight is not None:
        emphasis = "core" if role_weight >= 0.8 else "supporting"
        reasons.append(
            f"{skill_display} is a {emphasis} requirement for {role_name} "
            f"(weight {role_weight:g})."
        )
    else:
        reasons.append(f"Covers {skill_display}.")

    if is_gap:
        reasons.append("Your most recent assessment flagged this skill as a gap.")

    if assessment_type:
        reasons.append(f"{role_name or 'This role'} tests it as {assessment_type}.")

    if resource_verification.is_official_documentation(resource.url_host):
        reasons.append(f"Published by {resource.provider} as its own official documentation.")
    else:
        reasons.append(f"Published by {resource.provider}.")

    if resource.verification_status == VERIFICATION_LINK_CHECKED and resource.last_verified_at:
        reasons.append(f"Link last checked on {resource.last_verified_at.date().isoformat()}.")
    else:
        # Said plainly rather than omitted. A student deciding whether to trust a link deserves
        # to know the difference between "reviewed publisher" and "we opened it today".
        reasons.append("Publisher reviewed; the link itself has not been opened by TALVIORA AI.")

    return tuple(reasons)


def _query_for_skills(db: Session, skill_names: Sequence[str]) -> Dict[str, List[LearningResource]]:
    """Every active resource for a batch of skill names, keyed by the caller's own strings.

    One query for the whole batch. A role has up to a dozen weighted skills and this sits
    behind a screen a student opens often, so a per-skill query would be an N+1 on the main
    read path -- the same reason M5.1's `resolve_many` exists.
    """
    if not skill_names:
        return {}

    folded_for = {name: skill_vocabulary.fold_skill_name(name) for name in skill_names}
    canonical = skill_vocabulary.resolve_many(db, skill_names)
    canonical_ids = {entry.id for entry in canonical.values() if entry is not None}
    folded_values = set(folded_for.values())

    conditions = [LearningResource.skill_name_folded.in_(folded_values)]
    if canonical_ids:
        # Catches a resource curated under a different spelling of the same canonical skill --
        # the whole point of M5.1's alias table.
        conditions.append(LearningResource.canonical_skill_id.in_(canonical_ids))

    rows = (
        db.query(LearningResource)
        .filter(
            LearningResource.is_active.is_(True),
            LearningResource.verification_status != VERIFICATION_INACTIVE,
            or_(*conditions),
        )
        .all()
    )

    # Index the result both ways, then fan out to the caller's strings.
    by_folded: Dict[str, List[LearningResource]] = {}
    by_canonical: Dict[int, List[LearningResource]] = {}
    for row in rows:
        by_folded.setdefault(row.skill_name_folded, []).append(row)
        if row.canonical_skill_id is not None:
            by_canonical.setdefault(row.canonical_skill_id, []).append(row)

    found: Dict[str, List[LearningResource]] = {}
    for name in skill_names:
        collected: Dict[int, LearningResource] = {}
        for row in by_folded.get(folded_for[name], ()):
            collected[row.id] = row
        entry = canonical.get(name)
        if entry is not None:
            for row in by_canonical.get(entry.id, ()):
                collected[row.id] = row
        found[name] = list(collected.values())
    return found


def resources_for_skill(
    db: Session,
    skill_name: str,
    *,
    difficulty: Optional[str] = None,
    resource_type: Optional[str] = None,
    limit: int = DEFAULT_LIMIT_PER_SKILL,
    role_name: Optional[str] = None,
    role_weight: Optional[float] = None,
    assessment_type: Optional[str] = None,
    is_gap: bool = False,
    basis: str = BASIS_SKILL_ONLY,
) -> List[ResourceMatch]:
    """Ranked resources for one skill, custom and AI-generated names included.

    An unknown skill is not an error and not an empty special case: it is looked up by its
    folded name exactly as a canonical one is, so a student whose career path was generated by
    a model still gets whatever has been curated under that spelling.
    """
    limit = max(1, min(limit, MAX_LIMIT_PER_SKILL))
    candidates = _query_for_skills(db, [skill_name]).get(skill_name, [])

    if resource_type is not None:
        candidates = [row for row in candidates if row.resource_type == resource_type]
    if difficulty is not None:
        # A filter, unlike the `difficulty` used for ordering below, which only biases.
        candidates = [row for row in candidates if row.difficulty == difficulty]

    candidates.sort(key=lambda row: _sort_key(row, difficulty))

    display = skill_vocabulary.canonical_name_for(db, skill_name)
    return [
        ResourceMatch(
            resource=row,
            basis=basis,
            reasons=_reasons_for(
                row,
                skill_display=display,
                role_name=role_name,
                role_weight=role_weight,
                assessment_type=assessment_type,
                is_gap=is_gap,
            ),
            role_weight=role_weight,
        )
        for row in candidates[:limit]
    ]


def role_requirements(db: Session, role) -> List[Tuple[str, float, str]]:
    """A role's curated requirements as `(skill_name, weight, assessment_type)`, heaviest first.

    Extracted so that every reader of a role's requirements -- the resource list, and M5.3's
    learning plan -- resolves them through one rule instead of each growing its own copy. Two
    copies of this query is how the version fallback below silently stops matching: one caller
    gets the legacy table and the other gets nothing, for the same role, on the same request.

    `role` is an already-resolved Role, not an id. Resolution through the identity redirect is
    the caller's job, because a caller that has to 404 on an unknown role needs to distinguish
    "no such role" from "a real role with no curated requirements", and an id-taking helper
    returning `[]` would flatten those two into the same answer.

    Falls back to the legacy `role_skill_weights` table when the active version holds no rows,
    matching skill_graph.get_versioned_role_skill_weights rather than inventing a second rule.
    """
    from app.models.role_skill_weight_source import RoleSkillWeightSource

    rows = (
        db.query(
            RoleSkillWeightSource.skill_name,
            RoleSkillWeightSource.weight,
            RoleSkillWeightSource.assessment_type,
        )
        .filter(
            RoleSkillWeightSource.role_id == role.id,
            RoleSkillWeightSource.version == role.active_weight_version,
        )
        .all()
    )
    if not rows:
        from app.models.role_skill_weight import RoleSkillWeight

        rows = (
            db.query(RoleSkillWeight.skill, RoleSkillWeight.weight, RoleSkillWeight.assessment_type)
            .filter(RoleSkillWeight.role_id == role.id)
            .all()
        )

    # Heaviest requirement first, then alphabetical so equal weights have a stable order.
    return sorted(
        ((str(name), float(weight), str(assessment_type)) for name, weight, assessment_type in rows),
        key=lambda row: (-row[1], row[0].casefold()),
    )


def resources_for_role(
    db: Session,
    role_id: int,
    *,
    per_skill: int = 2,
    gap_skills: Optional[Iterable[str]] = None,
) -> Tuple[List[ResourceMatch], List[str]]:
    """Resources for a role's curated requirements, heaviest skill first.

    Returns `(matches, unresourced_skills)`. The second half is as important as the first: a
    role whose requirements include skills nothing has been curated for must say so, rather
    than quietly returning a shorter list that looks complete.
    """
    from app.services import role_identity

    role = role_identity.canonical_role_by_id(db, role_id)
    if role is None:
        return [], []

    ordered = role_requirements(db, role)
    if not ordered:
        return [], []

    gaps = {skill_vocabulary.fold_skill_name(name) for name in (gap_skills or ())}
    skill_names = [row[0] for row in ordered]
    available = _query_for_skills(db, skill_names)

    matches: List[ResourceMatch] = []
    unresourced: List[str] = []
    # Keyed on the URL, not the row id. The same page is curated as a *separate row* per
    # skill (OWASP Top 10 serves both security fundamentals and common vulnerabilities),
    # so those rows have different ids and an id-keyed guard would let the duplicate
    # through -- which is exactly what a student would notice.
    seen_urls: set = set()

    for skill_name, weight, assessment_type in ordered:
        rows = available.get(skill_name, [])
        if not rows:
            unresourced.append(skill_name)
            continue

        is_gap = skill_vocabulary.fold_skill_name(skill_name) in gaps
        # A gap is an argument for starting easier, so bias ordering toward beginner material.
        target_difficulty = "beginner" if is_gap else None
        rows = sorted(rows, key=lambda row: _sort_key(row, target_difficulty))

        taken = 0
        for row in rows:
            if row.url in seen_urls:
                # Legitimately curated for two of this role's skills; shown once.
                continue
            seen_urls.add(row.url)
            matches.append(
                ResourceMatch(
                    resource=row,
                    basis=BASIS_SKILL_GAP if is_gap else BASIS_ROLE_REQUIREMENT,
                    reasons=_reasons_for(
                        row,
                        skill_display=skill_name,
                        role_name=role.name,
                        role_weight=float(weight),
                        assessment_type=assessment_type,
                        is_gap=is_gap,
                    ),
                    role_weight=float(weight),
                    requirement_skill=skill_name,
                )
            )
            taken += 1
            if taken >= max(1, per_skill):
                break

    return matches, unresourced


def resources_for_task_skill(
    db: Session,
    skill_tag: str,
    *,
    task_type: Optional[str] = None,
    limit: int = DEFAULT_LIMIT_PER_SKILL,
) -> List[ResourceMatch]:
    """Resources for a roadmap task's skill, biased by what the task asks the student to do.

    A 'practice' day wants exercises; a 'learn' day wants the tutorial. The bias is applied by
    reordering, never by filtering -- a skill whose only curated resource is documentation
    still returns it on a practice day rather than returning nothing.
    """
    matches = resources_for_skill(db, skill_tag, limit=MAX_LIMIT_PER_SKILL, basis=BASIS_ROADMAP_TASK)

    preferred_types = {
        "learn": (RESOURCE_TYPE_OFFICIAL_TUTORIAL, RESOURCE_TYPE_DOCUMENTATION, RESOURCE_TYPE_COURSE),
        "practice": (RESOURCE_TYPE_PRACTICE, RESOURCE_TYPE_EXERCISES, RESOURCE_TYPE_PROJECT),
        "test": (RESOURCE_TYPE_PRACTICE, RESOURCE_TYPE_EXERCISES),
        "interview": (RESOURCE_TYPE_INTERVIEW_PREP, RESOURCE_TYPE_PRACTICE),
    }.get((task_type or "").lower())

    if preferred_types:
        matches.sort(key=lambda match: 0 if match.resource.resource_type in preferred_types else 1)

    return matches[: max(1, min(limit, MAX_LIMIT_PER_SKILL))]
