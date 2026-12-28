"""M5.2 -- response and request shapes for the learning-resource APIs.

Two things these schemas deliberately do not have: a boolean called `verified`, and a progress
percentage. Both would be read as stronger claims than the platform can support, so the fields
below report the underlying state instead and let the client render it honestly.
"""

import datetime
from typing import Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.models.learning_progress import PROGRESS_STATES


class LearningResourceRead(BaseModel):
    """One resource as a client renders it.

    `verification_status` is reported rather than flattened to a boolean. `curated` means the
    publisher was reviewed and the URL validated offline; `link_checked` means someone actually
    fetched it, and only then is `last_verified_at` set. A client that renders both as one tick
    would be making the claim this milestone exists to avoid.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    skill_name: str
    title: str
    provider: str
    url: str
    resource_type: str
    difficulty: str
    language: str
    #: NULL when the publisher states no duration. Clients show nothing, never a guess.
    estimated_minutes: Optional[int] = None
    pricing: str
    description: Optional[str] = None
    verification_status: str
    last_verified_at: Optional[datetime.datetime] = None
    #: True only for a technology's own documentation. A claim about provenance, not reachability.
    is_official_source: bool = False


class LearningProgressRead(BaseModel):
    """A student's own state on a resource. Absent entirely when they have none."""

    model_config = ConfigDict(from_attributes=True)

    state: str
    last_accessed_at: Optional[datetime.datetime] = None
    completed_at: Optional[datetime.datetime] = None
    roadmap_task_id: Optional[int] = None
    updated_at: datetime.datetime


class ResourceRecommendationRead(BaseModel):
    """A resource, why it was chosen, and what the student has done with it."""

    resource: LearningResourceRead
    #: What the selection actually knew: skill_only, role_requirement, roadmap_task or
    #: skill_gap. A skill_only recommendation must not be presented as tailored to anybody.
    basis: str
    #: Assembled from stored values only -- never model output, never a fabricated citation.
    reasons: List[str]
    #: The M5.1 curated weight for this skill on the role, when a role took part.
    role_weight: Optional[float] = None
    progress: Optional[LearningProgressRead] = None


class SkillResourcesRead(BaseModel):
    """Everything known about one skill's learning resources."""

    skill_name: str
    #: The vocabulary's spelling when it knows the skill, the caller's own when it does not.
    canonical_name: str
    #: True when nothing has been curated for this skill. The honest empty state, carried
    #: explicitly so a client never has to infer it from a zero-length list.
    insufficient_data: bool
    recommendations: List[ResourceRecommendationRead]


class RoleResourcesRead(BaseModel):
    """Resources across a role's curated requirements, heaviest requirement first."""

    role_id: int
    role_name: str
    #: Requirements with no curated resource, named rather than omitted. A shorter list that
    #: looks complete is the failure mode M5.1's `insufficient_data` was introduced to avoid.
    unresourced_skills: List[str]
    insufficient_data: bool
    recommendations: List[ResourceRecommendationRead]


class TaskResourcesRead(BaseModel):
    """Resources supporting one roadmap task."""

    roadmap_task_id: int
    skill_tag: str
    task_type: str
    task_status: str
    insufficient_data: bool
    recommendations: List[ResourceRecommendationRead]


class LearningActivityEntryRead(BaseModel):
    resource: LearningResourceRead
    progress: LearningProgressRead


class LearningActivityRead(BaseModel):
    total: int
    entries: List[LearningActivityEntryRead]


class UpdateProgressRequest(BaseModel):
    """An explicit statement by the student about their own work."""

    state: str = Field(description=f"One of: {', '.join(PROGRESS_STATES)}")
    #: Optional context: the roadmap task the student reached this resource from. Verified to
    #: belong to the same profile before it is stored.
    roadmap_task_id: Optional[int] = None


class RecordAccessRequest(BaseModel):
    """Notes that the student opened the resource. Does not complete anything."""

    roadmap_task_id: Optional[int] = None


class PlanProjectRead(BaseModel):
    """A project from the student's own Career Path that demonstrates this skill.

    Theirs, not a generic suggestion: these rows come from `career_path_projects`, generated
    for their target role. A student with no Career Path yet gets an empty list rather than a
    placeholder, because there is genuinely nothing of theirs to show.
    """

    id: int
    title: str
    difficulty: str
    status: str  # not_started | in_progress | completed


class PlanRequirementRead(BaseModel):
    """One role requirement inside a learning plan, with this student's position on it.

    No percentage here either (see the module docstring). `priority` is a band and `counts` on
    the parent is a tally; `evidence_state` and `confidence_band` are the evidence engine's own
    vocabulary, passed through so this screen cannot disagree with the Skill Passport.
    """

    skill_name: str
    weight: float
    assessment_type: str
    evidence_state: str  # claimed | supported | strong | verified | stale
    confidence_band: str  # none | low | moderate | high | very_high
    priority: str  # focus_now | build_next | maintain | satisfied
    objective: str
    reasons: List[str]
    #: False means nothing verified has been curated for this skill yet. Reported, not hidden.
    has_resources: bool
    resources: List[ResourceRecommendationRead]
    #: The student's own projects demonstrating this skill, and the practice assessment
    #: their Career Path already attached to it. Reading material teaches a skill; these two
    #: are how it gets applied and proved, which is why a plan that offered only resources
    #: was half a plan. Empty and None respectively when the student has no Career Path.
    projects: List[PlanProjectRead] = []
    practice_blueprint_id: Optional[int] = None


class NextActionRead(BaseModel):
    """The single next step. `kind` is learn | prove | none -- see learning_plan."""

    kind: str
    skill_name: Optional[str] = None
    resource_id: Optional[int] = None
    resource_title: Optional[str] = None
    reason: str
    #: Set only on a `prove` action whose skill already has a practice assessment, so the
    #: client can offer the round rather than only naming it. Never minted for the occasion.
    blueprint_id: Optional[int] = None


class RoleLearningPlanRead(BaseModel):
    role_id: int
    role_name: str
    requirements: List[PlanRequirementRead]
    #: Requirements of this role that no curated resource serves.
    unresourced_skills: List[str]
    #: True when the role holds no curated requirements at all; the reason says why in words.
    insufficient_data: bool
    insufficient_data_reason: Optional[str] = None
    #: priority band -> number of requirements in it.
    counts: Dict[str, int]
    next_action: NextActionRead
