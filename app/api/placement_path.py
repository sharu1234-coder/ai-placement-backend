import logging
from typing import List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.ai.provider import AIProvider, get_ai_provider
from app.api.deps import get_current_user, get_db
from app.api.idempotency_errors import idempotency_http_error
from app.core.rate_limit import limiter
from app.models.user import User
from app.schemas.placement_path import (
    PlacementPathGenerationStatusRead,
    PlacementPathRead,
    PlacementPathTopicRead,
    PracticeHandoffRead,
    UpdatePlacementPathTopicRequest,
)
from app.services import async_operations, idempotency, placement_path_service
from app.services.profile_service import get_or_create_profile
from app.services.skill_matching import NoResumeAnalysisError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/placement-path", tags=["placement-path"])


@router.post(
    "/generate",
    response_model=PlacementPathGenerationStatusRead,
    status_code=status.HTTP_202_ACCEPTED,
)
@limiter.limit("10/hour")
def generate(
    request: Request,
    background_tasks: BackgroundTasks,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    ai_provider: AIProvider = Depends(get_ai_provider),
) -> PlacementPathGenerationStatusRead:
    """Starts the student's first placement path, or a regeneration of it -- the same operation
    either way, and the previous path is superseded rather than deleted.

    202, not 201. The generation is the longest AI call in the app -- ~163s measured against a
    local model -- and holding a mobile request open for it means the phone's own timeout decides
    the outcome, not the server. What this returns is the state of the generation; the path
    itself is read from GET /placement-path/current once that state is `completed`, and
    GET /placement-path/status is how a client that was restarted finds out.

    What stayed synchronous is the part the student needs an answer to while they are still
    listening: whether they can generate a path at all. No analysed resume, or a resume with
    nothing placement-relevant in it, is still a 422 on this request -- deferring those would
    turn a clear "upload a resume first" into a four-minute wait ending in a generic failure.
    """
    # Stamped first, and deliberately not inside the background task below. The business guard
    # decides whether this request overlapped a generation already in flight by comparing that
    # generation's completion against when this request arrived; read inside the task, "when
    # this request arrived" quietly becomes "when the scheduler got round to it", and a request
    # that really was concurrent reads as a later one asking for a fresh path -- a second
    # ~163-second model call for a path that already exists. Measured, not guessed: that is the
    # race CI found on this endpoint once generation moved off the request thread.
    request_arrived_at = idempotency.utcnow()

    profile = get_or_create_profile(db, current_user)

    # Before the claim, deliberately. A request that cannot possibly generate must not take an
    # idempotency claim, because taking one and then 422-ing would leave the student's next --
    # correct -- attempt under the same key answering 409 for a request that never ran.
    try:
        placement_path_service.build_generation_specs(db, profile.id)
    except NoResumeAnalysisError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    except placement_path_service.NoPlacementRelevantSkillsError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))

    try:
        outcome = idempotency.claim(
            db,
            profile.id,
            operation=placement_path_service.PLACEMENT_PATH_OPERATION,
            idempotency_key=idempotency_key,
            params={},
        )
    except idempotency.IdempotencyError as exc:
        raise idempotency_http_error(
            exc, logger, placement_path_service.PLACEMENT_PATH_OPERATION
        )

    if outcome.is_replay:
        # This exact key already ran. Report what it produced rather than generating a second
        # path: a replayed regenerate that actually regenerated would retire the path the first
        # one built, which is the specific harm the claim exists to prevent.
        return _generation_status(db, profile.id)

    # ensure_placement_path, not generate_placement_path, and it keeps running inside the
    # background task unchanged. The claim taken above is keyed on the client's Idempotency-Key
    # and only ever collapses one request's own retransmissions; the business guard inside
    # ensure_placement_path is keyed on the profile and is what stops two *different* requests
    # from both paying for a generation and both leaving an active path behind. Moving the call
    # off the request thread does not change either of those -- the guard now waits here instead
    # of in the handler, which is where waiting belongs.
    assert outcome.claim_id is not None  # a non-replay outcome always carries one
    # A plain int, read before the close. Capturing `profile` and reading `profile.id` inside
    # the task raises DetachedInstanceError the moment the request's session goes -- the same
    # trap idempotency.Outcome documents for claim_id, found here the same way: by running it.
    profile_id = profile.id
    db.close()
    background_tasks.add_task(
        async_operations.run_deferred,
        claim_id=outcome.claim_id,
        operation=placement_path_service.PLACEMENT_PATH_OPERATION,
        result_kind="placement_path",
        work=lambda session: placement_path_service.ensure_placement_path(
            session, profile_id, ai_provider, started_at=request_arrived_at
        ).id,
        session_factory=async_operations.background_session_factory(db),
    )
    return PlacementPathGenerationStatusRead(
        state=async_operations.STATE_PROCESSING,
        detail=async_operations.detail_for(async_operations.STATE_PROCESSING),
        path_id=None,
    )


@router.get("/status", response_model=PlacementPathGenerationStatusRead)
def get_generation_status(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PlacementPathGenerationStatusRead:
    """Where a generation got to. Deliberately not rate-limited beyond the global default: this
    is what a phone polls every few seconds for up to several minutes, and throttling it would
    make a slow generation look like a failed one."""
    return _generation_status(db, get_or_create_profile(db, current_user).id)


def _generation_status(db: Session, profile_id: int) -> PlacementPathGenerationStatusRead:
    status_now = async_operations.latest_status(
        db, profile_id, placement_path_service.PLACEMENT_PATH_OPERATION
    )
    return PlacementPathGenerationStatusRead(
        state=status_now.state,
        detail=status_now.detail,
        path_id=status_now.result_id,
    )


@router.get("/current", response_model=Optional[PlacementPathRead])
def get_current(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Optional[PlacementPathRead]:
    profile = get_or_create_profile(db, current_user)
    return placement_path_service.get_current_placement_path(db, profile.id)


@router.get("/history", response_model=List[PlacementPathRead])
def get_history(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> List[PlacementPathRead]:
    """Every path this profile has ever had (active and superseded), most recent first --
    the "Saved Roadmaps" screen's data source."""
    profile = get_or_create_profile(db, current_user)
    return placement_path_service.get_placement_path_history(db, profile.id)


@router.post("/topics/{topic_id}/start", response_model=PlacementPathTopicRead)
def start_topic(
    topic_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PlacementPathTopicRead:
    profile = get_or_create_profile(db, current_user)
    try:
        return placement_path_service.start_topic(db, profile.id, topic_id)
    except placement_path_service.PlacementPathTopicNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except placement_path_service.TopicLockedError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))


@router.post("/topics/{topic_id}/practice", response_model=PracticeHandoffRead)
@limiter.limit("20/hour")
def practice(
    request: Request,
    topic_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PracticeHandoffRead:
    """Get-or-creates a single-skill AssessmentBlueprint scoped to this topic, then hands off
    entirely to the existing, unmodified assessment flow (POST /assessments {blueprint_id})."""
    profile = get_or_create_profile(db, current_user)
    try:
        blueprint_id = placement_path_service.get_or_create_practice_blueprint(db, profile.id, topic_id)
        return PracticeHandoffRead(blueprint_id=blueprint_id)
    except placement_path_service.PlacementPathTopicNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except placement_path_service.TopicLockedError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except placement_path_service.NoAssessmentPathError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))


@router.patch("/topics/{topic_id}", response_model=PlacementPathTopicRead)
def update_topic(
    topic_id: int,
    payload: UpdatePlacementPathTopicRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PlacementPathTopicRead:
    """The honest manual-completion fallback -- only for topics with no practice path (the
    checkpoint stages). Topics with a practice path can only be completed by passing the
    scoped assessment, enforced by the service layer."""
    profile = get_or_create_profile(db, current_user)
    try:
        return placement_path_service.mark_topic_complete_manual(db, profile.id, topic_id)
    except placement_path_service.PlacementPathTopicNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except placement_path_service.TopicLockedError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except placement_path_service.ManualCompletionNotAllowedError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
