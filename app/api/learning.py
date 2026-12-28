"""M5.2 -- authenticated read and progress APIs for verified learning resources.

Additive throughout: no existing route's shape changes, and nothing here is reachable without
authentication. Every endpoint that accepts an id the client chose -- a resource or a roadmap
task -- re-derives ownership from the authenticated profile, and reports a stranger's record as
404 rather than 403 so the response cannot be used to enumerate what exists.

No AI provider is injected anywhere in this module. Resource selection is deterministic (see
`app/services/learning_resources.py`), so these routes need no AI boundary and cannot stall on
a model call.
"""

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db
from app.core.rate_limit import limiter
from app.models.user import User
from app.schemas.learning import (
    LearningActivityEntryRead,
    LearningActivityRead,
    LearningProgressRead,
    LearningResourceRead,
    NextActionRead,
    PlanProjectRead,
    PlanRequirementRead,
    RecordAccessRequest,
    ResourceRecommendationRead,
    RoleLearningPlanRead,
    RoleResourcesRead,
    SkillResourcesRead,
    TaskResourcesRead,
    UpdateProgressRequest,
)
from app.services import learning_plan, learning_resources, resource_verification, skill_vocabulary
from app.services import learning_progress_service as progress_service
from app.services.profile_service import get_or_create_profile

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/learning", tags=["learning"])


def _resource_read(resource) -> LearningResourceRead:
    return LearningResourceRead(
        id=resource.id,
        skill_name=resource.skill_name,
        title=resource.title,
        provider=resource.provider,
        url=resource.url,
        resource_type=resource.resource_type,
        difficulty=resource.difficulty,
        language=resource.language,
        estimated_minutes=resource.estimated_minutes,
        pricing=resource.pricing,
        description=resource.description,
        verification_status=resource.verification_status,
        last_verified_at=resource.last_verified_at,
        is_official_source=resource_verification.is_official_documentation(resource.url_host),
    )


def _recommendation_read(match, progress=None) -> ResourceRecommendationRead:
    return ResourceRecommendationRead(
        resource=_resource_read(match.resource),
        basis=match.basis,
        reasons=list(match.reasons),
        role_weight=match.role_weight,
        progress=LearningProgressRead.model_validate(progress) if progress is not None else None,
    )


@router.get("/resources", response_model=SkillResourcesRead)
def resources_for_skill(
    skill: str = Query(
        min_length=1,
        max_length=100,
        description="The skill to find resources for, by name.",
    ),
    difficulty: Optional[str] = Query(default=None, description="beginner, intermediate or advanced"),
    resource_type: Optional[str] = Query(default=None),
    limit: int = Query(default=learning_resources.DEFAULT_LIMIT_PER_SKILL, ge=1, le=25),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> SkillResourcesRead:
    """Resources for one skill, by name.

    The skill arrives as a query parameter rather than a path segment, and that is forced by
    the data: canonical skill names include "HTML/CSS" and "CI/CD", and AI-generated career
    paths produce names like "LangChain / LlamaIndex". A path parameter cannot carry a slash --
    the router would read it as another segment and never match -- so those skills would have
    been unreachable through this endpoint.

    Accepts any skill string the platform stores, including free text a model generated. The
    lookup folds the name exactly as M5.1's vocabulary does, so an unknown skill is an ordinary
    miss rather than an error.
    """
    profile = get_or_create_profile(db, current_user)
    matches = learning_resources.resources_for_skill(
        db, skill, difficulty=difficulty, resource_type=resource_type, limit=limit
    )
    progress = progress_service.progress_for_resources(db, profile.id, [m.resource.id for m in matches])
    return SkillResourcesRead(
        skill_name=skill,
        canonical_name=skill_vocabulary.canonical_name_for(db, skill),
        insufficient_data=not matches,
        recommendations=[_recommendation_read(m, progress.get(m.resource.id)) for m in matches],
    )


@router.get("/roles/{role_id}/resources", response_model=RoleResourcesRead)
def resources_for_role(
    role_id: int,
    per_skill: int = Query(default=2, ge=1, le=5),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> RoleResourcesRead:
    """Resources across a role's curated requirements, heaviest requirement first.

    Reads M5.1's versioned weights at the role's active version and follows the same role
    identity redirect every other reader does, so a deprecated duplicate resolves to the
    surviving role instead of returning nothing.
    """
    from app.services import role_identity

    role = role_identity.canonical_role_by_id(db, role_id)
    if role is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Role not found")

    profile = get_or_create_profile(db, current_user)
    matches, unresourced = learning_resources.resources_for_role(db, role.id, per_skill=per_skill)
    progress = progress_service.progress_for_resources(db, profile.id, [m.resource.id for m in matches])
    return RoleResourcesRead(
        role_id=role.id,
        role_name=role.name,
        unresourced_skills=unresourced,
        insufficient_data=not matches,
        recommendations=[_recommendation_read(m, progress.get(m.resource.id)) for m in matches],
    )


@router.get("/roles/{role_id}/plan", response_model=RoleLearningPlanRead)
def learning_plan_for_role(
    role_id: int,
    per_skill: int = Query(default=2, ge=1, le=5),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> RoleLearningPlanRead:
    """This student's learning plan for a role: requirements, evidence, resources, next step.

    Composes engines that already exist (see `app/services/learning_plan.py`) and introduces no
    new score. Follows the same role identity redirect every other reader does, so a deprecated
    duplicate resolves to the surviving role, and 404s an unknown role id.

    The plan is always built for the *authenticated* profile: the route accepts no profile id,
    so there is no cross-profile surface here to defend. A role nobody has curated yet comes
    back with `insufficient_data` and a reason rather than an invented set of requirements.
    """
    from app.services import role_identity

    role = role_identity.canonical_role_by_id(db, role_id)
    if role is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Role not found")

    profile = get_or_create_profile(db, current_user)
    plan = learning_plan.build_role_learning_plan(db, profile.id, role, per_skill=per_skill)

    return RoleLearningPlanRead(
        role_id=plan.role_id,
        role_name=plan.role_name,
        requirements=[
            PlanRequirementRead(
                skill_name=requirement.skill_name,
                weight=requirement.weight,
                assessment_type=requirement.assessment_type,
                evidence_state=requirement.evidence_state,
                confidence_band=requirement.confidence_band,
                priority=requirement.priority,
                objective=requirement.objective,
                reasons=list(requirement.reasons),
                has_resources=requirement.has_resources,
                resources=[
                    _recommendation_read(match, plan.progress_by_resource_id.get(match.resource.id))
                    for match in requirement.resources
                ],
                projects=[
                    PlanProjectRead(
                        id=project.id,
                        title=project.title,
                        difficulty=project.difficulty,
                        status=project.status,
                    )
                    for project in requirement.projects
                ],
                practice_blueprint_id=requirement.practice_blueprint_id,
            )
            for requirement in plan.requirements
        ],
        unresourced_skills=list(plan.unresourced_skills),
        insufficient_data=plan.insufficient_data,
        insufficient_data_reason=plan.insufficient_data_reason,
        counts=plan.counts,
        next_action=NextActionRead(
            kind=plan.next_action.kind,
            skill_name=plan.next_action.skill_name,
            resource_id=plan.next_action.resource_id,
            resource_title=plan.next_action.resource_title,
            reason=plan.next_action.reason,
            blueprint_id=plan.next_action.blueprint_id,
        ),
    )


@router.get("/roadmap-tasks/{task_id}/resources", response_model=TaskResourcesRead)
def resources_for_roadmap_task(
    task_id: int,
    limit: int = Query(default=learning_resources.DEFAULT_LIMIT_PER_SKILL, ge=1, le=25),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> TaskResourcesRead:
    """Resources supporting one of this student's roadmap tasks.

    Ownership is proven by joining through `roadmaps`; a task belonging to anyone else is 404.
    """
    profile = get_or_create_profile(db, current_user)
    try:
        task, matches, progress = progress_service.resources_for_task(db, profile.id, task_id, limit=limit)
    except progress_service.RoadmapTaskNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))

    return TaskResourcesRead(
        roadmap_task_id=task.id,
        skill_tag=task.skill_tag,
        task_type=task.task_type,
        task_status=task.status,
        insufficient_data=not matches,
        recommendations=[_recommendation_read(m, progress.get(m.resource.id)) for m in matches],
    )


@router.get("/resources/{resource_id}", response_model=ResourceRecommendationRead)
def resource_detail(
    resource_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ResourceRecommendationRead:
    """One resource, with this student's progress on it if any."""
    profile = get_or_create_profile(db, current_user)
    try:
        resource = progress_service.offered_resource(db, resource_id)
    except progress_service.ResourceNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))

    matches = learning_resources.resources_for_skill(db, resource.skill_name, limit=25)
    match = next((m for m in matches if m.resource.id == resource.id), None)
    if match is None:
        # Reachable when a filter would have excluded it from its own skill's list; the detail
        # view still answers, with the same reasons the list would have given.
        match = learning_resources.ResourceMatch(
            resource=resource,
            basis=learning_resources.BASIS_SKILL_ONLY,
            reasons=(f"Covers {resource.skill_name}.", f"Published by {resource.provider}."),
        )

    return _recommendation_read(match, progress_service.get_progress(db, profile.id, resource.id))


@router.put("/resources/{resource_id}/progress", response_model=LearningProgressRead)
@limiter.limit("120/hour")
def update_progress(
    request: Request,
    resource_id: int,
    payload: UpdateProgressRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> LearningProgressRead:
    """Record what the student says about their own work. Explicit only.

    Idempotent by design: the same state submitted twice leaves the same single row, which is
    why this is a PUT and not a POST.
    """
    profile = get_or_create_profile(db, current_user)
    try:
        row = progress_service.set_progress(
            db, profile.id, resource_id, payload.state, roadmap_task_id=payload.roadmap_task_id
        )
    except progress_service.InvalidProgressStateError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    except progress_service.ResourceNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except progress_service.RoadmapTaskNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    return LearningProgressRead.model_validate(row)


@router.post("/resources/{resource_id}/open", response_model=LearningProgressRead)
@limiter.limit("240/hour")
def record_open(
    request: Request,
    resource_id: int,
    payload: RecordAccessRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> LearningProgressRead:
    """Note that the student opened the resource.

    Starts an untouched resource and records the time. It does not complete the resource and it
    does not move the roadmap task -- a task is only ever completed through its own endpoint.
    """
    profile = get_or_create_profile(db, current_user)
    try:
        row = progress_service.record_access(
            db, profile.id, resource_id, roadmap_task_id=payload.roadmap_task_id
        )
    except progress_service.ResourceNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except progress_service.RoadmapTaskNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    return LearningProgressRead.model_validate(row)


@router.get("/activity", response_model=LearningActivityRead)
def learning_activity(
    state: Optional[str] = Query(default=None, description="Filter by progress state"),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> LearningActivityRead:
    """This student's learning activity, most recently updated first."""
    profile = get_or_create_profile(db, current_user)
    try:
        rows, total = progress_service.list_activity(db, profile.id, state=state, limit=limit, offset=offset)
    except progress_service.InvalidProgressStateError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))

    return LearningActivityRead(
        total=total,
        entries=[
            LearningActivityEntryRead(
                resource=_resource_read(resource),
                progress=LearningProgressRead.model_validate(progress),
            )
            for progress, resource in rows
        ],
    )
