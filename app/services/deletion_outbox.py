"""Phase 1 of account deletion: revoke access and record the obligation, in one transaction.

The invariant this exists to hold, from docs/proposal-account-deletion-outbox.md section 1:
**never destroy the last pointer to an object that is still stored.** The previous design kept
it by deleting objects synchronously and abandoning the whole account deletion if storage was
unreachable -- correct, but it made a user's ability to leave depend on a bucket being up.

This design keeps the same invariant by writing the pointer down somewhere durable first. One
transaction:

1. read every storage key the profile owns;
2. insert a `deletion_requests` row and one `deletion_jobs` row per key;
3. revoke access -- bump `token_version`, clear `is_active`, drop provider credentials and
   reset tokens;
4. minimise the user row's directly identifying columns;
5. delete the profile-owned rows, including `resumes`;
6. commit.

Nothing here touches object storage or any other network service, so Phase 1 cannot fail
because storage is down -- and because the job insert and the resume delete are the same
transaction, a failure at any point leaves both the key and the object in place.

The user row itself survives this phase. Access was revoked in step 3, so its continued
existence grants nothing, and while it exists the request can be reasoned about operationally.
The worker deletes it after the last object is gone.
"""

from __future__ import annotations

import datetime
import logging
import uuid
from typing import Optional

from sqlalchemy.orm import Session

from app.models.deletion_job import DeletionJob
from app.models.deletion_request import DeletionRequest
from app.models.resume import Resume
from app.models.resume_slot_claim import ResumeSlotClaim
from app.models.user import User
from app.storage.identity import StorageIdentity, recorded_identity

logger = logging.getLogger(__name__)


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def collect_storage_keys(
    db: Session, profile_id: int
) -> list[tuple[Optional[StorageIdentity], str]]:
    """Every (recorded destination, key) pair the profile owns, deduplicated.

    Read before anything is deleted, because afterwards there is nowhere left to read it from.
    Deduplicated here as well as by the unique constraint: two resume rows may legitimately
    reference one object, and that is one object to erase, not two jobs that race each other.

    The destination comes from the resume row, not from settings, and that is the Stage B.2
    correction. This function used to read `StorageIdentity.from_settings()` once and stamp it
    on every key, with a comment claiming it was "the only moment at which the configuration
    and the object are known to agree". That is true of a *job*, which is created and executed
    within one configuration era if nothing changes in between -- but it was never true of a
    resume, whose file was written whenever the student uploaded it. So the job recorded the
    configuration current at deletion time, the worker compared that against the live provider,
    found them equal, and confirmed a destination nobody had checked against the object. The
    guard was real; what it verified was not.

    None means the resume predates identity capture, and it is passed through rather than
    filled in. `enqueue` writes a job with no revision, the worker holds it for an operator,
    and nothing is erased on a guess -- which is the whole point, because a key absent from the
    wrong bucket is an idempotent success that would mark the job done and delete the last row
    holding the key.

    `resumes.file_path` is not the only profile-owned storage key in this schema: a resume
    upload in flight when this runs has already saved its object and committed that key onto
    its `ResumeSlotClaim` row (`pending_storage_key`, set by
    app.services.resume_slots.mark_slot_pending_upload before the Resume row for it even
    exists -- see app/models/resume_slot_claim.py). `account_service.delete_account` deletes
    every `ResumeSlotClaim` row for the profile as part of its own FK clean-up, in the same
    transaction as this function's caller enqueues jobs in -- so a pending claim's key has to be
    collected here too, or that delete would destroy the last pointer to an object this
    function never saw. When a third kind of object appears it is added here, and the parity
    test in tests/unit/test_deletion_outbox.py is what will notice if it is not.

    A pending claim's key carries no recorded identity of its own (unlike a Resume's six
    `storage_*` columns) -- it is passed through as `None`, exactly like a legacy resume that
    predates identity capture, and the worker holds it for an operator rather than guessing. That
    is deliberately the same conservative answer `enqueue` already gives a legacy key: safe, if
    less convenient, and correct is what a race this narrow needs.
    """
    # The key and the six destination columns, and nothing else. Selecting whole `Resume`
    # entities here would load `raw_text` -- the entire extracted text of every resume the
    # profile owns -- to read a path and six short strings from each. `recorded_identity` is
    # duck-typed over the `storage_*` attributes, so a Row satisfies it exactly as a model
    # instance does.
    rows = (
        db.query(
            Resume.file_path,
            Resume.storage_provider,
            Resume.storage_bucket,
            Resume.storage_endpoint,
            Resume.storage_region,
            Resume.storage_expected_owner,
            Resume.storage_config_revision,
        )
        .filter(Resume.profile_id == profile_id, Resume.file_path.isnot(None))
        .all()
    )
    seen: dict[str, Optional[StorageIdentity]] = {}
    for row in rows:
        key = row.file_path
        if not key or key in seen:
            continue
        seen[key] = recorded_identity(row)

    pending_keys = (
        db.query(ResumeSlotClaim.pending_storage_key)
        .filter(
            ResumeSlotClaim.profile_id == profile_id,
            ResumeSlotClaim.resume_id.is_(None),
            ResumeSlotClaim.pending_storage_key.isnot(None),
        )
        .all()
    )
    for (key,) in pending_keys:
        if not key or key in seen:
            continue
        # No identity to read: a claim's pending_storage_key never carries one. None here means
        # exactly what it means for a legacy resume -- enqueue's current_provider fallback names
        # the backend for an operator, and identity_refusal holds the job rather than guessing.
        seen[key] = None
    return [(key_identity, key) for key, key_identity in seen.items()]


def enqueue(
    db: Session, *, original_user_id: int, keys: list[tuple[Optional[StorageIdentity], str]]
) -> DeletionRequest:
    """Insert the request and its jobs. Caller owns the transaction, deliberately.

    No commit and no flush-and-forget: this has to be part of the same unit of work as the row
    deletions, or the two can diverge. `db.flush()` is called only to obtain the request id for
    the job rows, which keeps everything inside the caller's transaction.
    """
    request = DeletionRequest(
        request_uuid=str(uuid.uuid4()),
        original_user_id=original_user_id,
        status="pending",
    )
    db.add(request)
    db.flush()

    now = _now()
    # Resolved once for the whole batch, and only when a legacy key is actually present.
    # `from_settings()` re-reads configuration, so calling it inside the loop would repeat that
    # per key for no benefit -- every legacy job in one request gets the same value anyway.
    current_provider: Optional[str] = None
    if any(identity is None for identity, _ in keys):
        current_provider = StorageIdentity.from_settings().provider

    for identity, key in keys:
        db.add(
            DeletionJob(
                deletion_request_id=request.id,
                # `storage_provider` is NOT NULL, so a resume with no recorded destination
                # still needs a value here. It is informational only in that case: the NULL
                # revision below is what `recorded_identity` reads, and it returns None for the
                # whole identity regardless of what this says, so the worker holds the job. The
                # current provider name is written because it is the most useful thing an
                # operator can see about a job they will have to resolve by hand -- never as a
                # claim about where the object is.
                storage_provider=(identity.provider if identity else current_provider),
                storage_key=key,
                # The destination, written in the same transaction as the job itself, so a job
                # can never exist without the identity it must be verified against. The
                # revision is also the marker that capture happened at all -- the worker reads
                # a NULL there as "this job predates identity capture" and holds it, rather
                # than binding it to whatever is configured at execution time.
                storage_bucket=identity.bucket if identity else None,
                storage_endpoint=identity.endpoint if identity else None,
                storage_region=identity.region if identity else None,
                # The owner guard travels with the job so the worker can send it as
                # ExpectedBucketOwner. NULL means no guard was configured at capture time,
                # which is a supported state and not the same as unverified.
                storage_expected_owner=identity.expected_owner if identity else None,
                # NULL here is the "never captured" marker the worker fails closed on. It is
                # the one field that must not be invented.
                storage_config_revision=identity.revision if identity else None,
                status="pending",
                attempts=0,
                # Claimable at once. The 5-minute pickup target is about how often the worker
                # looks, not about holding the job back.
                next_attempt_at=now,
            )
        )
    db.flush()
    return request


def revoke_access(db: Session, user: User) -> None:
    """Make every issued credential useless, without deleting the row.

    `token_version` is the mechanism: `app/core/security.py` embeds it in access and refresh
    tokens and the WebSocket handshake checks it, so incrementing it invalidates everything
    already issued, including sessions currently open. `is_active` false closes the ordinary
    login path as well.

    There is no `deleting` status column on `users` -- the proposal's schema is additive and
    alters no existing table, so the open `deletion_requests` row is the marker and these two
    existing columns do the revoking.
    """
    user.token_version = (user.token_version or 0) + 1
    user.is_active = False


def minimise(db: Session, user: User) -> None:
    """Remove directly identifying columns that the erasure itself does not need.

    The email is replaced rather than nulled because the column is NOT NULL and unique, and
    because a freed address should be reusable immediately -- a user who deletes their account
    and signs up again must not be blocked by their own tombstone. The replacement is derived
    from the request's own uuid space, not from the old address, so it is not reversible.

    The password hash is replaced with a value no password can produce. It is not nulled for
    the same NOT NULL reason.
    """
    user.email = f"deleted-{uuid.uuid4().hex}@deleted.invalid"
    user.password_hash = "!deleted"


def unresolved_request_for(db: Session, user_id: int) -> Optional[DeletionRequest]:
    """An open request for this user, if one exists. Makes a repeated request idempotent."""
    from app.models.deletion_request import UNRESOLVED_STATUSES

    return (
        db.query(DeletionRequest)
        .filter(
            DeletionRequest.original_user_id == user_id,
            DeletionRequest.status.in_(UNRESOLVED_STATUSES),
        )
        .first()
    )
