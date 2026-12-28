"""M5.3-C -- one student's learning plan for one role, composed from engines that already exist.

This module adds no engine and owns no table. It reads four existing sources and joins them:

  * ``learning_resources.role_requirements``   -- what the role demands, and how heavily (M5.1/B3)
  * ``evidence_engine.get_all_skill_evidence`` -- what this student has actually proven
  * ``learning_resources.resources_for_role``  -- which verified resources serve those demands
  * ``learning_progress_service``              -- where this student has got to on each resource

No model is consulted anywhere here. As in ``learning_resources``, every field a student sees is
assembled from stored values, so "why am I being shown this?" has an answer they can check.

What this module deliberately does NOT produce
----------------------------------------------
A percentage. The product already carries five separate meters -- EVIDENCE COVERAGE, READINESS,
Apply readiness, PREPARATION and PERFORMANCE -- each computed from its own input set. A sixth
number derived from yet another input set would be read as contradicting them, and a student
cannot act on a disagreement between two scores. A plan therefore reports *bands and counts*:
which requirements need attention, in what order, and how many sit in each band. Ordering is
total and deterministic, which is what a plan is actually for.

It also never asserts completion, in either direction:

  * A resource the student merely opened is ``IN_PROGRESS`` and nothing more, which is
    ``learning_progress_service.record_access``'s own rule, not a second one invented here.
  * A requirement reaches ``satisfied`` only when the evidence engine independently reports
    ``verified`` -- never because the resources attached to it have been marked done. Finishing
    a tutorial is not evidence of the skill, and treating it as evidence is precisely the
    progress inflation the evidence ladder exists to prevent.
"""

import dataclasses
from typing import Dict, List, Optional, Sequence, Tuple

from sqlalchemy.orm import Session

from app.models.learning_progress import PROGRESS_COMPLETED
from app.services import evidence_engine, learning_resources
from app.services import learning_progress_service as progress_service

#: Priority bands, in the order a student should work through them. These are bands, not a
#: score (see the module docstring); the band names are the vocabulary the client renders.
PRIORITY_FOCUS_NOW = "focus_now"
PRIORITY_BUILD_NEXT = "build_next"
PRIORITY_MAINTAIN = "maintain"
PRIORITY_SATISFIED = "satisfied"
PRIORITY_ORDER = (PRIORITY_FOCUS_NOW, PRIORITY_BUILD_NEXT, PRIORITY_MAINTAIN, PRIORITY_SATISFIED)

#: How far each evidence state is from proven. Keys are `evidence_engine`'s own state
#: vocabulary, reused rather than re-derived -- a second opinion on what "strong" means is
#: exactly how two screens start disagreeing about the same skill. `stale` ranks with
#: `supported` rather than with `claimed`: the student did once demonstrate it, so the work
#: ahead is a refresh, not a first pass.
_EVIDENCE_GAP_RANK = {
    "verified": 0,
    "strong": 1,
    "supported": 2,
    "stale": 2,
    "claimed": 3,
}
_UNKNOWN_STATE_GAP = 3

#: Weight thresholds. 0.8 is the boundary M5.1's WEIGHT_SCALE already uses to separate "the
#: competency this role is named for" from "a competency the role also needs"; 0.6 separates
#: the latter from skills carried only by category convention.
_HEAVY_WEIGHT = 0.8
_MID_WEIGHT = 0.6

#: What the student is working *towards* for each requirement, keyed by the stored
#: `assessment_type`. These state how the requirement is assessed -- they are not a syllabus,
#: do not claim a curriculum, and are not generated. An unrecognised assessment type falls back
#: rather than being dropped, because a requirement with no objective still has to be shown.
_OBJECTIVE_TEMPLATES = {
    "coding": "Solve {skill} problems correctly under time pressure.",
    "technical": "Explain and apply {skill} in a technical interview.",
    "tool": "Demonstrate working proficiency with {skill}.",
    "case_study": "Work a {skill} case through end to end.",
    "sql": "Write and tune {skill} queries against a real schema.",
    "statistics": "Interpret {skill} results and justify the conclusion.",
    "aptitude": "Clear a timed {skill} screening round.",
}
_OBJECTIVE_FALLBACK = "Build demonstrable proficiency in {skill}."

#: `next_action.kind`. `learn` means the catalogue still has unfinished material for the
#: highest-priority gap. `prove` means it does not -- every curated resource for that gap is
#: already marked complete, or none was ever curated -- so the remaining work is producing
#: evidence, not consuming material. `none` means no requirement carries a gap.
NEXT_ACTION_LEARN = "learn"
NEXT_ACTION_PROVE = "prove"
NEXT_ACTION_NONE = "none"


def _priority_for(weight: float, evidence_state: str) -> str:
    """Band a requirement from its weight and the student's evidence for it.

    The full rule, as a table (rows are weight, columns are evidence state)::

        weight    claimed     supported/stale   strong     verified
        >= 0.8    focus_now   focus_now         maintain   satisfied
        0.6-0.7   build_next  build_next        maintain   satisfied
        <= 0.5    build_next  maintain          maintain   satisfied

    Two properties are deliberate. `verified` is `satisfied` at every weight, because proven is
    proven regardless of how much the role cares. And a `claimed` skill never drops below
    `build_next` even at the lowest weight: zero evidence on a requirement the role actually
    lists is always worth something, and burying it would hide the cheapest wins on the board.
    """
    gap = _EVIDENCE_GAP_RANK.get(evidence_state, _UNKNOWN_STATE_GAP)
    if gap == 0:
        return PRIORITY_SATISFIED
    if gap == 1:
        return PRIORITY_MAINTAIN
    if weight >= _HEAVY_WEIGHT:
        return PRIORITY_FOCUS_NOW
    if weight >= _MID_WEIGHT or gap >= _UNKNOWN_STATE_GAP:
        return PRIORITY_BUILD_NEXT
    return PRIORITY_MAINTAIN


def _objective_for(skill_name: str, assessment_type: str) -> str:
    template = _OBJECTIVE_TEMPLATES.get((assessment_type or "").lower(), _OBJECTIVE_FALLBACK)
    return template.format(skill=skill_name)


@dataclasses.dataclass(frozen=True)
class PlanRequirement:
    """One role requirement, with this student's position on it."""

    skill_name: str
    weight: float
    assessment_type: str
    #: `evidence_engine`'s state and band, passed through unchanged.
    evidence_state: str
    confidence_band: str
    priority: str
    objective: str
    #: Why this requirement sits where it does, in stored terms the student can check.
    reasons: Tuple[str, ...]
    resources: Tuple[learning_resources.ResourceMatch, ...]

    @property
    def has_resources(self) -> bool:
        """False means nothing verified has been curated for this skill *yet*.

        Reported rather than hidden. A requirement with no resource is still a real requirement,
        and a plan that silently dropped it would show a student a shorter list that looks
        complete -- the same failure `resources_for_role`'s `unresourced_skills` exists to stop.
        """
        return bool(self.resources)


@dataclasses.dataclass(frozen=True)
class NextAction:
    kind: str
    skill_name: Optional[str]
    resource_id: Optional[int]
    resource_title: Optional[str]
    reason: str


@dataclasses.dataclass(frozen=True)
class RoleLearningPlan:
    role_id: int
    role_name: str
    requirements: Tuple[PlanRequirement, ...]
    #: Requirements of this role that no curated resource serves, by name.
    unresourced_skills: Tuple[str, ...]
    #: resource id -> LearningProgress row, for the resources this plan mentions.
    progress_by_resource_id: Dict[int, object]
    next_action: NextAction
    #: True when the role holds no curated requirements at all, which is the honest state for
    #: the 29 roles M5.3-B3 deliberately refused to curate rather than weight from peripheral
    #: skills. `insufficient_data_reason` says so in words.
    insufficient_data: bool
    insufficient_data_reason: Optional[str]
    #: priority band -> number of requirements in it. Counts, not a score.
    counts: Dict[str, int]


def _requirement_reasons(
    *,
    role_name: str,
    skill_name: str,
    weight: float,
    evidence_state: str,
    confidence_band: str,
    has_resources: bool,
) -> Tuple[str, ...]:
    reasons = [
        f"{role_name} weights {skill_name} at {weight:.1f} in its curated requirements.",
        f"Your evidence for {skill_name} is {evidence_state} (confidence: {confidence_band}).",
    ]
    if not has_resources:
        reasons.append("No verified resource has been curated for this skill yet.")
    return tuple(reasons)


def _build_next_action(
    requirements: Sequence[PlanRequirement],
    progress_by_resource_id: Dict[int, object],
) -> NextAction:
    """The single next step, taken from the already-ordered requirement list.

    Walks the plan in its own order and stops at the first requirement that still carries a gap.
    If the catalogue has unfinished material for it, that is the step. If every curated resource
    for it is already complete -- or none was ever curated -- the step is to produce evidence
    instead, phrased with `evidence_engine.next_action_hint` so the wording matches what the
    Skill Passport and Career Twin already say about that state.
    """
    for requirement in requirements:
        if requirement.priority == PRIORITY_SATISFIED:
            continue
        for match in requirement.resources:
            progress = progress_by_resource_id.get(match.resource.id)
            state = getattr(progress, "state", None)
            if state == PROGRESS_COMPLETED:
                continue
            return NextAction(
                kind=NEXT_ACTION_LEARN,
                skill_name=requirement.skill_name,
                resource_id=match.resource.id,
                resource_title=match.resource.title,
                reason=(
                    f"{requirement.skill_name} is your highest-priority gap for this role "
                    f"({requirement.priority.replace('_', ' ')}), and this resource has not "
                    f"been completed."
                ),
            )
        return NextAction(
            kind=NEXT_ACTION_PROVE,
            skill_name=requirement.skill_name,
            resource_id=None,
            resource_title=None,
            reason=evidence_engine.next_action_hint(requirement.skill_name, requirement.evidence_state),
        )

    return NextAction(
        kind=NEXT_ACTION_NONE,
        skill_name=None,
        resource_id=None,
        resource_title=None,
        reason="Every curated requirement for this role already has verified evidence.",
    )


def build_role_learning_plan(
    db: Session,
    profile_id: int,
    role,
    *,
    per_skill: int = 2,
) -> RoleLearningPlan:
    """Compose this student's plan for `role`.

    `role` is an already-resolved Role, not an id: resolving it through the identity redirect
    (and 404-ing an unknown one) belongs to the caller, which has to tell "no such role" apart
    from "a real role nobody has curated yet". This function reports the second as
    `insufficient_data` and never invents requirements to fill it.
    """
    requirements_rows = learning_resources.role_requirements(db, role)
    if not requirements_rows:
        return RoleLearningPlan(
            role_id=role.id,
            role_name=role.name,
            requirements=(),
            unresourced_skills=(),
            progress_by_resource_id={},
            next_action=NextAction(
                kind=NEXT_ACTION_NONE,
                skill_name=None,
                resource_id=None,
                resource_title=None,
                reason=(
                    f"No skill requirements have been curated for {role.name} yet, so no plan "
                    f"can be built from evidence."
                ),
            ),
            insufficient_data=True,
            insufficient_data_reason=(
                f"{role.name} holds no curated skill requirements. Its defining competency is "
                f"not yet in the skill vocabulary, so weighting it from peripheral skills would "
                f"misreport what this role needs."
            ),
            counts={band: 0 for band in PRIORITY_ORDER},
        )

    skill_names = [row[0] for row in requirements_rows]
    evidence_views = evidence_engine.get_all_skill_evidence(db, profile_id, skill_names)
    # get_all_skill_evidence documents that it preserves input order, so zip keeps the pairing
    # correct even for two skills whose names differ only by case. `strict=True` turns that
    # documented contract into an enforced one: if the engine ever returns a different number of
    # views than it was asked for, this raises instead of silently pairing each skill with the
    # evidence belonging to a different one, which would misreport every requirement below it.
    evidence_by_skill = dict(zip(skill_names, evidence_views, strict=True))

    priorities = {
        skill_name: _priority_for(weight, evidence_by_skill[skill_name].state)
        for skill_name, weight, _ in requirements_rows
    }

    # The first production caller of `gap_skills`. The parameter has existed in
    # learning_resources since M5.2 and biases ordering toward beginner material for a skill the
    # student has a gap in, but until now only a test ever passed it -- every production call
    # site used the default, so the bias never ran for a real student.
    gap_skills = [
        skill_name
        for skill_name, _, _ in requirements_rows
        if priorities[skill_name] in (PRIORITY_FOCUS_NOW, PRIORITY_BUILD_NEXT)
    ]

    matches, unresourced = learning_resources.resources_for_role(
        db,
        role.id,
        per_skill=per_skill,
        gap_skills=gap_skills,
    )
    progress_by_resource_id = progress_service.progress_for_resources(
        db, profile_id, [match.resource.id for match in matches]
    )

    # Grouped on `requirement_skill`, never on `resource.skill_name`. A resource matched
    # through the alias table is curated under a different spelling than the requirement that
    # pulled it in -- B4's "Databases" requirement is served by a resource whose own skill_name
    # is "PostgreSQL" -- so grouping on the resource's spelling drops exactly the rows M5.1's
    # alias table exists to find, and reports the requirement as having no resource while
    # `unresourced_skills` correctly says it has one.
    matches_by_skill: Dict[str, List[learning_resources.ResourceMatch]] = {}
    for match in matches:
        matches_by_skill.setdefault(match.requirement_skill or match.resource.skill_name, []).append(match)

    built: List[PlanRequirement] = []
    for skill_name, weight, assessment_type in requirements_rows:
        view = evidence_by_skill[skill_name]
        skill_matches = tuple(matches_by_skill.get(skill_name, ()))
        built.append(
            PlanRequirement(
                skill_name=skill_name,
                weight=weight,
                assessment_type=assessment_type,
                evidence_state=view.state,
                confidence_band=view.confidence_band,
                priority=priorities[skill_name],
                objective=_objective_for(skill_name, assessment_type),
                reasons=_requirement_reasons(
                    role_name=role.name,
                    skill_name=skill_name,
                    weight=weight,
                    evidence_state=view.state,
                    confidence_band=view.confidence_band,
                    has_resources=bool(skill_matches),
                ),
                resources=skill_matches,
            )
        )

    # Band first, then heaviest requirement, then alphabetical -- a total order, so two requests
    # for an unchanged profile return the same plan in the same sequence.
    built.sort(key=lambda req: (PRIORITY_ORDER.index(req.priority), -req.weight, req.skill_name.casefold()))

    counts = {band: 0 for band in PRIORITY_ORDER}
    for requirement in built:
        counts[requirement.priority] += 1

    return RoleLearningPlan(
        role_id=role.id,
        role_name=role.name,
        requirements=tuple(built),
        unresourced_skills=tuple(unresourced),
        progress_by_resource_id=progress_by_resource_id,
        next_action=_build_next_action(built, progress_by_resource_id),
        insufficient_data=False,
        insufficient_data_reason=None,
        counts=counts,
    )
