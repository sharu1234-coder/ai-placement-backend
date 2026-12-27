import datetime
import logging
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db
from app.api.idempotency_errors import idempotency_http_error
from app.core.rate_limit import limiter
from app.core.security import verify_password
from app.models.certification import Certification
from app.models.education import Education
from app.models.experience import Experience
from app.models.project import Project
from app.models.role import ROLE_STATUS_DEPRECATED, ROLE_STATUS_NOT_A_ROLE, Role
from app.models.role_skill_weight import RoleSkillWeight
from app.models.role_skill_weight_source import RoleSkillWeightSource
from app.models.skill import Skill
from app.models.skill_vocabulary import SkillVocabulary
from app.models.user import User
from app.schemas.profile import (
    RoleRead,
    RoleRequirementSkillRead,
    RoleRequirementsRead,
    RoleSelectRequest,
    SecondaryRoleSelectRequest,
    StudentProfileRead,
    StudentProfileUpsert,
)
from app.schemas.profile_items import (
    CertificationCreate,
    CertificationRead,
    EducationCreate,
    EducationRead,
    ExperienceCreate,
    ExperienceRead,
    ProjectCreate,
    ProjectRead,
    SkillCreate,
    SkillRead,
)
from app.schemas.user import AccountDeleteRequest
from app.services import idempotency, role_identity
from app.services.account_service import delete_account
from app.services.profile_service import get_or_create_profile, profile_read
from app.storage.provider import StorageProvider, get_storage_provider

logger = logging.getLogger(__name__)

router = APIRouter(tags=["users"])


def _delete_owned(db: Session, model, item_id: int, profile_id: int) -> None:
    """Shared by the education/skills/projects/experience/certifications DELETE routes
    below -- PROJECT_HANDOFF.md section 6 requires "deletion controls for user data";
    these sub-resources previously had no delete path at all."""
    item = db.get(model, item_id)
    if item is None or item.profile_id != profile_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    db.delete(item)
    db.commit()


@router.get("/roles", response_model=list[RoleRead])
def list_roles(
    db: Session = Depends(get_db),
    measurable: Optional[bool] = Query(
        None,
        description="true returns only roles that have weights to measure against.",
    ),
    include_non_roles: bool = Query(
        True,
        description="false excludes the category/industry rows that were seeded into this table.",
    ),
    include_deprecated: bool = Query(
        True, description="false excludes duplicates that redirect to a canonical role."
    ),
) -> list[RoleRead]:
    """The role catalog.

    Every filter is opt-in and every default preserves the original behaviour exactly: with no
    query parameters this returns the same rows, in the same order, as it did before M5.1. That
    matters because the Android role picker calls it with no parameters
    (data/remote/UsersApi.kt), so hiding "Core Engineering", "Consulting", "Finance" or
    "Investment Banking" from it is a user-visible change and therefore an explicit product
    decision, not a silent side effect of this milestone.

    `measurable` is answered from the data in one aggregate query rather than per role -- this
    endpoint returns the whole catalog, so a per-role check would be an N+1 behind the role
    picker.
    """
    query = db.query(Role)
    if not include_non_roles:
        query = query.filter(Role.status != ROLE_STATUS_NOT_A_ROLE)
    if not include_deprecated:
        query = query.filter(Role.status != ROLE_STATUS_DEPRECATED)
    roles = query.order_by(Role.name).all()

    # One query for the whole catalog: which roles have at least one weight at their own active
    # version. Falls back to the legacy table for a role whose active version was never curated,
    # matching skill_graph.get_versioned_role_skill_weights.
    versioned = {
        row[0]
        for row in db.query(RoleSkillWeightSource.role_id)
        .join(Role, Role.id == RoleSkillWeightSource.role_id)
        .filter(RoleSkillWeightSource.version == Role.active_weight_version)
        .distinct()
        .all()
    }
    legacy = {row[0] for row in db.query(RoleSkillWeight.role_id).distinct().all()}

    def _measurable(role: Role) -> bool:
        if role.status == ROLE_STATUS_NOT_A_ROLE:
            return False
        target_id = role.canonical_role_id or role.id
        return target_id in versioned or target_id in legacy

    results = []
    for role in roles:
        is_measurable = _measurable(role)
        if measurable is True and not is_measurable:
            continue
        if measurable is False and is_measurable:
            continue
        payload = RoleRead.model_validate(role)
        payload.measurable = is_measurable
        payload.insufficient_data = not is_measurable
        results.append(payload)
    return results


@router.get("/roles/{role_id}/requirements", response_model=RoleRequirementsRead)
def get_role_requirements(role_id: int, db: Session = Depends(get_db)) -> RoleRequirementsRead:
    """What a role requires, with the provenance and confidence of every weight.

    A deprecated duplicate answers 200 with the canonical role's requirements and
    `role.canonical_role_id` populated, rather than a redirect: the Android client uses Retrofit
    and would need redirect handling it does not have, and a 200 that names where the answer
    came from is more useful than a 3xx anyway.

    A role with no curated weights answers 200 with an empty `skills` list and
    `insufficient_data=True`. That is the honest shape -- the same reason
    career_twin_service publishes None rather than 0 for an evidence-coverage figure it cannot
    compute: an empty requirement set presented as fact would read as "this role needs nothing".
    """
    role = db.query(Role).filter(Role.id == role_id).first()
    if role is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Role not found")

    target = role_identity.canonical_role(db, role)
    rows = (
        db.query(RoleSkillWeightSource, SkillVocabulary.key)
        .join(SkillVocabulary, SkillVocabulary.id == RoleSkillWeightSource.canonical_skill_id)
        .filter(
            RoleSkillWeightSource.role_id == target.id,
            RoleSkillWeightSource.version == target.active_weight_version,
        )
        .order_by(RoleSkillWeightSource.weight.desc(), RoleSkillWeightSource.skill_name)
        .all()
    )

    payload_role = RoleRead.model_validate(role)
    if not rows or role.status == ROLE_STATUS_NOT_A_ROLE:
        payload_role.measurable = False
        payload_role.insufficient_data = True
        return RoleRequirementsRead(role=payload_role, insufficient_data=True, skills=[])

    payload_role.measurable = True
    payload_role.insufficient_data = False
    first = rows[0][0]
    return RoleRequirementsRead(
        role=payload_role,
        version=first.version,
        provenance=first.provenance,
        observed_at=first.observed_at,
        # The weakest band across the set, not the strongest: a requirement set is only as
        # trustworthy as its least-evidenced skill.
        confidence_band=_weakest_band([row[0].confidence_band for row in rows]),
        insufficient_data=False,
        skills=[
            RoleRequirementSkillRead(
                skill=source.skill_name,
                canonical_key=canonical_key,
                weight=source.weight,
                assessment_type=source.assessment_type,
                provenance=source.provenance,
                confidence_band=source.confidence_band,
                evidence_notes=source.evidence_notes,
            )
            for source, canonical_key in rows
        ],
    )


def _weakest_band(bands: list[str]) -> str:
    for band in ("low", "medium", "high"):
        if band in bands:
            return band
    return "low"


@router.get("/users/me", response_model=StudentProfileRead)
def get_my_profile(
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> StudentProfileRead:
    return profile_read(get_or_create_profile(db, current_user), current_user)


@router.put("/users/me", response_model=StudentProfileRead)
def update_my_profile(
    payload: StudentProfileUpsert,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> StudentProfileRead:
    profile = get_or_create_profile(db, current_user)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(profile, field, value)
    db.commit()
    db.refresh(profile)
    return profile_read(profile, current_user)


@router.delete("/users/me", status_code=status.HTTP_204_NO_CONTENT)
def delete_my_account(
    payload: AccountDeleteRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: StorageProvider = Depends(get_storage_provider),
) -> None:
    """Complete account deletion (PROJECT_HANDOFF.md section 6 / production-readiness item
    5) -- requires the current password so a stolen/leaked access token alone can't trigger
    an irreversible wipe. Erases the profile and every row derived from it (resumes,
    assessments, interviews, roadmaps, job matches/descriptions), not just the user row --
    see app/services/account_service.py for why each table is safe to remove this way."""
    if not verify_password(payload.password, current_user.password_hash):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Incorrect password")
    delete_account(db, current_user, storage)


@router.post("/users/me/role", response_model=StudentProfileRead)
def select_role(
    payload: RoleSelectRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> StudentProfileRead:
    """Primary target role -- either a catalog pick (role_id) or a free-text role the
    student typed in (custom_role), mutually exclusive (RoleSelectRequest enforces
    exactly one is set). Picking one clears the other."""
    profile = get_or_create_profile(db, current_user)

    if payload.role_id is not None:
        role = db.get(Role, payload.role_id)
        if role is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Role not found")
        profile.target_role_id = role.id
        profile.custom_target_role = None
    else:
        profile.target_role_id = None
        profile.custom_target_role = payload.custom_role

    db.commit()
    db.refresh(profile)
    return profile_read(profile, current_user)


@router.post("/users/me/role/secondary", response_model=StudentProfileRead)
def select_secondary_role(
    payload: SecondaryRoleSelectRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> StudentProfileRead:
    role = db.get(Role, payload.role_id)
    if role is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Role not found")

    profile = get_or_create_profile(db, current_user)
    profile.secondary_target_role_id = role.id
    db.commit()
    db.refresh(profile)
    return profile_read(profile, current_user)


@router.post("/users/me/onboarding/complete", response_model=StudentProfileRead)
def complete_onboarding(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> StudentProfileRead:
    """Idempotent -- marks onboarding done on first call, a no-op (same timestamp) on
    any repeat call. A dedicated endpoint rather than a field on the general PUT
    /users/me upsert so there's no ambiguity about ever "uncompleting" onboarding via
    an omitted field."""
    profile = get_or_create_profile(db, current_user)
    if profile.onboarding_completed_at is None:
        profile.onboarding_completed_at = datetime.datetime.now(datetime.timezone.utc)
        db.commit()
        db.refresh(profile)
    return profile_read(profile, current_user)


@router.post(
    "/users/me/education", response_model=EducationRead, status_code=status.HTTP_201_CREATED
)
def add_education(
    payload: EducationCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Education:
    profile = get_or_create_profile(db, current_user)
    item = Education(profile_id=profile.id, **payload.model_dump())
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


@router.get("/users/me/education", response_model=list[EducationRead])
def list_education(
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> list[Education]:
    profile = get_or_create_profile(db, current_user)
    return db.query(Education).filter(Education.profile_id == profile.id).all()


@router.delete("/users/me/education/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_education(
    item_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> None:
    profile = get_or_create_profile(db, current_user)
    _delete_owned(db, Education, item_id, profile.id)


@router.post("/users/me/skills", response_model=SkillRead, status_code=status.HTTP_201_CREATED)
def add_skill(
    payload: SkillCreate,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Skill:
    profile = get_or_create_profile(db, current_user)

    def perform() -> tuple[Skill, int]:
        item = Skill(profile_id=profile.id, **payload.model_dump())
        db.add(item)
        db.commit()
        db.refresh(item)
        return item, item.id

    def read_back(skill_id: int) -> Optional[Skill]:
        existing = db.get(Skill, skill_id)
        # Ownership re-checked rather than inferred from the claim, so a result id can never be
        # read across profiles even if a key were somehow shared.
        return existing if existing is not None and existing.profile_id == profile.id else None

    try:
        # Nothing deduplicates skills, so a replay leaves the same skill listed twice on the
        # student's profile -- visible, and theirs to clean up.
        return idempotency.run_once(
            db,
            profile.id,
            operation="profile.add_skill",
            idempotency_key=idempotency_key,
            params=payload.model_dump(),
            perform=perform,
            read_back=read_back,
            result_kind="skill",
        )
    except idempotency.IdempotencyError as exc:
        raise idempotency_http_error(exc, logger, "profile.add_skill")


@router.get("/users/me/skills", response_model=list[SkillRead])
def list_skills(
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> list[Skill]:
    profile = get_or_create_profile(db, current_user)
    return db.query(Skill).filter(Skill.profile_id == profile.id).all()


@router.delete("/users/me/skills/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_skill(
    item_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> None:
    profile = get_or_create_profile(db, current_user)
    _delete_owned(db, Skill, item_id, profile.id)


@router.post(
    "/users/me/projects", response_model=ProjectRead, status_code=status.HTTP_201_CREATED
)
@limiter.limit("20/hour")
def add_project(
    request: Request,
    payload: ProjectCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Project:
    profile = get_or_create_profile(db, current_user)
    item = Project(profile_id=profile.id, **payload.model_dump())
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


@router.get("/users/me/projects", response_model=list[ProjectRead])
def list_projects(
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> list[Project]:
    profile = get_or_create_profile(db, current_user)
    return db.query(Project).filter(Project.profile_id == profile.id).all()


@router.delete("/users/me/projects/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_project(
    item_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> None:
    profile = get_or_create_profile(db, current_user)
    _delete_owned(db, Project, item_id, profile.id)


@router.post(
    "/users/me/experience", response_model=ExperienceRead, status_code=status.HTTP_201_CREATED
)
def add_experience(
    payload: ExperienceCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Experience:
    profile = get_or_create_profile(db, current_user)
    item = Experience(profile_id=profile.id, **payload.model_dump())
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


@router.get("/users/me/experience", response_model=list[ExperienceRead])
def list_experience(
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> list[Experience]:
    profile = get_or_create_profile(db, current_user)
    return db.query(Experience).filter(Experience.profile_id == profile.id).all()


@router.delete("/users/me/experience/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_experience(
    item_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> None:
    profile = get_or_create_profile(db, current_user)
    _delete_owned(db, Experience, item_id, profile.id)


@router.post(
    "/users/me/certifications",
    response_model=CertificationRead,
    status_code=status.HTTP_201_CREATED,
)
def add_certification(
    payload: CertificationCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Certification:
    profile = get_or_create_profile(db, current_user)
    item = Certification(profile_id=profile.id, **payload.model_dump())
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


@router.get("/users/me/certifications", response_model=list[CertificationRead])
def list_certifications(
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> list[Certification]:
    profile = get_or_create_profile(db, current_user)
    return db.query(Certification).filter(Certification.profile_id == profile.id).all()


@router.delete("/users/me/certifications/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_certification(
    item_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> None:
    profile = get_or_create_profile(db, current_user)
    _delete_owned(db, Certification, item_id, profile.id)
