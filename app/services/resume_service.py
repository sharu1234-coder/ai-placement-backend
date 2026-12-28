import datetime
import logging
import uuid
from pathlib import Path
from typing import Optional

from sqlalchemy.orm import Session

from app.ai.input_guard import render_prompt
from app.ai.output_guard import leaking_field
from app.ai.provider import AIGenerationError, AIProvider
from app.ai.schemas.resume import ParsedResume
from app.core.config import settings
from app.models.job_search_profile import JobSearchProfile
from app.models.placement_path import PlacementPath
from app.models.resume import Resume
from app.models.resume_analysis import ResumeAnalysis
from app.models.resume_ats_check import ResumeAtsCheck
from app.schemas.resume import (
    ResumeAnalysisRead,
    ResumeParseStatusRead,
    ResumeSummaryRead,
    ResumeUploadResponse,
)
from app.services import async_operations, idempotency
from app.services.ai_boundary import outside_transaction
from app.services.resume_docx_parsing import ResumeDocxParsingError, parse_docx_bounded
from app.services.resume_parsing import ResumeParsingError, parse_pdf_bounded
from app.services.resume_slots import (
    claim_resume_slot,
    finalize_resume_slot_in_transaction,
    mark_slot_pending_upload,
    release_resume_slot,
    release_slot_for_resume,
)
from app.storage.erasure import ERASURE_NOT_IMPLEMENTED
from app.storage.identity import (
    IDENTITY_INCOMPLETE,
    IDENTITY_UNDETERMINABLE,
    StorageIdentity,
    destination_refusal,
    recorded_identity,
)
from app.storage.provider import StorageError, StorageProvider

logger = logging.getLogger(__name__)

_PROMPT_PATH = Path(__file__).resolve().parent.parent / "ai" / "prompts" / "resume_parser_v3.txt"


class ResumeProcessingError(Exception):
    """Raised when the uploaded file can't be read at all (not a valid/readable PDF)."""


class ResumeStorageUnconfirmed(Exception):
    """The storage this request holds is not provably the storage that has the resume's file.

    Raised instead of doing the I/O, on every path that touches a resume's object -- upload,
    download, the ATS PDF read and deletion -- because the three ways this can go wrong are
    each worse than a refusal:

    * a **read** from the wrong destination finds nothing and reports a missing file, or, if a
      key ever collides, hands back an object that is not the one asked for;
    * an **erasure** against the wrong destination finds the key absent, and absence is
      idempotent success, so the rows are deleted while the object stays where it is;
    * an **upload** whose destination was never recorded leaves a row that no later request can
      safely act on, which is the legacy state this stage exists to stop creating more of.

    `code` is one of `app.storage.identity.IDENTITY_FAILURES`, the same taxonomy the deletion
    worker reports, so an operator reads one vocabulary across both. It names a condition and
    never a bucket, an endpoint, an account or a key.

    Every one of these is a fact about configuration rather than about the request, which is
    why callers answer 500 and not 503: nothing about it clears on its own.
    """

    def __init__(self, message: str, *, code: Optional[str] = None) -> None:
        super().__init__(message)
        self.code = code


class ResumeErasureFailed(Exception):
    """The resume's file could not be *proved* erased, so nothing was deleted.

    Deliberately not a boolean. `delete_resume` used to swallow every storage failure and
    delete the database rows anyway, which destroyed the only remaining pointer to an object
    that was still stored -- the exact invariant the account-deletion outbox exists to hold.
    Raising forces the caller to answer for it, and the resume and its file are both still
    there when it does.

    `code` is the erasure contract's code (`app.storage.erasure`), so the caller classifies
    with the same sets the deletion worker uses rather than inventing a second taxonomy. It
    names a condition, never a bucket, a key or a credential.
    """

    def __init__(self, message: str, *, code: Optional[str] = None) -> None:
        super().__init__(message)
        self.code = code


def capture_destination(storage: StorageProvider) -> StorageIdentity:
    """Where this provider is about to write, as a fact to persist beside the key.

    Read from the provider instance that will perform the `save`, not from settings. The two
    are normally the same, but only the instance can answer for itself, and a provider built
    from configuration that has since been re-read would make the recorded destination a claim
    about settings rather than about the object.

    Refuses rather than recording a partial answer. An identity that cannot be stated, or that
    does not say enough to find the object again (`s3` with no bucket), is worse than no
    identity at all: it looks captured, so every later request treats it as confirmable.
    """
    reader = getattr(storage, "identity", None)
    live = reader() if callable(reader) else None
    if live is None:
        raise ResumeStorageUnconfirmed(
            f"Storage provider {type(storage).__name__} cannot state where it stores objects",
            code=IDENTITY_UNDETERMINABLE,
        )
    if not live.is_complete:
        raise ResumeStorageUnconfirmed(
            f"Storage provider {type(storage).__name__} did not say enough about its "
            "destination to record it",
            code=IDENTITY_INCOMPLETE,
        )
    return live


def confirm_destination(resume: Resume, storage: StorageProvider, *, action: str) -> None:
    """Refuse unless this storage is provably the storage holding this resume's file.

    The single gate in front of every object operation on a resume. It compares the
    destination recorded when the file was written against the one the live provider states,
    using the same fail-closed rule as the deletion worker
    (`app.storage.identity.destination_refusal`) -- so a resume uploaded under one
    configuration cannot be read from, or erased from, another.

    A resume with no recorded destination is refused too. That is the whole point of not
    backfilling: the alternative is to assume current configuration, which is indistinguishable
    from a correct answer afterwards and is exactly how an object becomes permanently
    unreachable while we report it deleted. `scripts/review_resume_identity.py` lists these.

    `action` appears only in the log line, never in a response. Nothing here logs the key, the
    bucket or the endpoint: the resume id, the action and the refusal code carry the diagnosis,
    which is the rule Stage A set for the worker and Stage B.1 kept for this service.
    """
    refusal = destination_refusal(recorded_identity(resume), storage)
    if refusal is None:
        return
    logger.error(
        "Refusing to %s resume_id=%s: its storage destination is not confirmed (%s)",
        action,
        resume.id,
        refusal,
    )
    raise ResumeStorageUnconfirmed(
        f"The storage holding resume {resume.id} could not be confirmed", code=refusal
    )


def extract_text_from_pdf(file_bytes: bytes) -> str:
    """Parse a resume PDF, bounded by page count, extracted-text size and wall clock.

    Delegates the actual parse to `resume_parsing.parse_pdf_bounded`, which runs it in an
    isolated, killable subprocess -- see that module's docstring for why a thread-based
    timeout would not actually stop an oversized or pathological parse. Every failure mode
    it can raise is translated to `ResumeProcessingError` here, so every existing caller
    (app/api/resumes.py maps this one exception to a 422) keeps working unchanged; the
    richer exception types exist for this module's own tests, not for callers to branch on.
    """
    try:
        text = parse_pdf_bounded(file_bytes)
    except ResumeParsingError as exc:
        raise ResumeProcessingError(str(exc)) from exc

    if not text.strip():
        raise ResumeProcessingError(
            "No extractable text found in this PDF (it may be scanned/image-only)."
        )

    return text


def extract_text_from_docx(file_bytes: bytes) -> str:
    """Parse a resume DOCX, bounded the same way extract_text_from_pdf's PDF path is: page/
    entry/size/structure bounds and a killable subprocess, delegated to
    resume_docx_parsing.parse_docx_bounded -- see that module for why a DOCX (a ZIP of XML)
    needs its own, differently-shaped set of bounds rather than reusing the PDF ones.
    """
    try:
        text = parse_docx_bounded(file_bytes)
    except ResumeDocxParsingError as exc:
        raise ResumeProcessingError(str(exc)) from exc

    if not text.strip():
        raise ResumeProcessingError(
            "No extractable text found in this DOCX (it may be image-only; OCR is not supported)."
        )

    return text


#: Maps the format the API layer determined from the upload's actual bytes (never from the
#: client-supplied filename or Content-Type) to the extractor that knows how to read it, and
#: to the suffix _save_upload falls back to when the filename carries none of its own.
_EXTRACTORS = {
    "pdf": (extract_text_from_pdf, ".pdf"),
    "docx": (extract_text_from_docx, ".docx"),
}


def _build_prompt(raw_text: str) -> str:
    template = _PROMPT_PATH.read_text(encoding="utf-8")
    return render_prompt(template, resume_text=raw_text)


def _save_upload(
    storage: StorageProvider, profile_id: int, filename: str, file_bytes: bytes, *, default_suffix: str
) -> str:
    suffix = Path(filename).suffix or default_suffix
    key = f"resumes/{profile_id}_{uuid.uuid4().hex}{suffix}"
    return storage.save(key, file_bytes)


def to_analysis_read(analysis: ResumeAnalysis) -> ResumeAnalysisRead:
    return ResumeAnalysisRead(
        id=analysis.id,
        resume_id=analysis.resume_id,
        skills=analysis.extracted_skills,
        education=analysis.extracted_education,
        experience=analysis.extracted_experience,
        projects=analysis.extracted_projects,
        certifications=analysis.extracted_certifications,
        ats_score=analysis.ats_score,
        weak_sections=analysis.weak_sections,
        extraction_confidence=analysis.extraction_confidence,
    )


def _cleanup_after_storage_failure(
    db: Session, storage: StorageProvider, claim_id: int, storage_key: str
) -> None:
    """An object was durably saved to storage, but the attempt to make a Resume row point at
    it did not complete -- see process_resume_upload for the two places this can be reached
    from (the Resume insert/flush, or the atomic commit that links the claim to it).

    Erase the object and hand the slot back, but only ever in that order and only ever together:
    `_erase_stored_file` raises `ResumeErasureFailed` rather than returning on anything short of
    a verified erasure (same contract `delete_resume` relies on), so `release_resume_slot` below
    is unreachable unless the object is actually gone. A claim whose erasure could not be
    confirmed is deliberately left exactly as `mark_slot_pending_upload` committed it --
    unfinalized, still naming `storage_key` -- so it stays visible for a retry or an operator
    rather than being silently released while an object might still be sitting in storage with
    nothing left pointing at it.

    The rollback matters for the same reason `release_resume_slot`'s own does: whatever failed
    (a flush, a commit) may have left the session's transaction aborted, and nothing here must
    try to write through that until it is cleared.
    """
    db.rollback()
    _erase_stored_file(storage, storage_key, log_ref=f"claim_id={claim_id} (failed upload cleanup)")
    release_resume_slot(db, claim_id)


def store_resume_upload(
    db: Session,
    profile_id: int,
    filename: str,
    file_bytes: bytes,
    storage: StorageProvider,
    *,
    file_format: str = "pdf",
) -> int:
    """Phase 1: everything that has to happen while the student is still waiting.

    Text extraction, the storage write, the slot bookkeeping and the Resume row -- all of it
    fast, all of it needing the uploaded bytes, and all of it owning cleanup that can only be
    done here (an object written to storage with no row pointing at it must be erased before
    its slot is handed back, and the `except` below is the only place that knows whether a
    write happened). No AI provider is taken, because nothing in this phase calls one.

    Returns the committed resume's id. The row is durable and reads as `parse_status
    ="processing"` from the moment this returns, which is what makes phase 2 safe to defer:
    the student's upload is *kept* whether or not the parse ever runs.
    """
    # Claimed before any parsing, storage I/O, or DB row: a profile already at its cap is
    # refused for free, without paying for a parse that was always going to be thrown away.
    # See app/services/resume_slots.py for why this is a slot claim and not a COUNT(*) check.
    claim_id = claim_resume_slot(db, profile_id, max_resumes=settings.resume_max_per_profile)
    # Set the moment `_save_upload` returns -- see the `except` below, which branches on it.
    # Still None means no object was ever written, so handing the slot back is a plain delete;
    # once set, an object exists in storage that must be either linked to a Resume row or
    # erased, never silently forgotten (see mark_slot_pending_upload and
    # _cleanup_after_storage_failure).
    storage_key: Optional[str] = None
    try:
        extract_text, default_suffix = _EXTRACTORS[file_format]
        raw_text = extract_text(file_bytes)
        # Before the save, deliberately. If the provider cannot say where it writes, the honest
        # outcome is that nothing is stored -- an object on disk that no row can be proved to
        # point at is the orphan this stage exists to stop manufacturing.
        destination = capture_destination(storage)
        storage_key = _save_upload(
            storage, profile_id, filename, file_bytes, default_suffix=default_suffix
        )
        # Durable on its own, before the Resume row below is even built -- see that function's
        # own docstring for why this cannot wait to be bundled with the insert that follows.
        mark_slot_pending_upload(db, claim_id, storage_key)

        resume = Resume(
            profile_id=profile_id,
            file_path=storage_key,
            original_filename=filename,
            file_size_bytes=len(file_bytes),
            raw_text=raw_text,
            parse_status="processing",
            # The destination, written in the same INSERT as the key it belongs to, so a resume
            # cannot exist with a key whose destination was never recorded. The revision is also
            # the "captured" marker that `recorded_identity` reads -- a `local` resume has no
            # bucket either way, so without it there is no telling a pre-capture row from a
            # post-capture one.
            storage_provider=destination.provider,
            storage_bucket=destination.bucket,
            storage_endpoint=destination.endpoint,
            storage_region=destination.region,
            storage_expected_owner=destination.expected_owner,
            storage_config_revision=destination.revision,
        )
        db.add(resume)
        # Flush, not commit: this only needs resume.id assigned so the claim link below can
        # name it. The INSERT stays open in the same transaction as that link.
        db.flush()
        # The claim link lands in the SAME commit as the Resume row's own insert, right below --
        # the fix for Finding B's second failure window. Before this, the two were separate
        # commits, and a crash or a database failure between them left a real Resume row whose
        # claim was never linked, permanently costing the profile a slot.
        finalize_resume_slot_in_transaction(db, claim_id, resume.id)
        db.commit()
    except Exception:
        if storage_key is None:
            # Nothing was ever written to storage -- parsing, destination capture, or the save
            # call itself failed. The claim never recorded a pending upload, so handing it back
            # is a plain delete.
            release_resume_slot(db, claim_id)
        else:
            # An object exists in storage that no committed Resume row references. Must be
            # erased, and proven erased, before the slot it occupied can be handed back.
            _cleanup_after_storage_failure(db, storage, claim_id, storage_key)
        raise
    # A plain int, taken before the boundary below closes the session: the Resume object itself
    # does not survive it, and the id is the only thing needed to find the row again.
    resume_id = resume.id
    # The slot is now spent on a real resume. From here on a failure (the AI parse failing,
    # the profile being deleted mid-parse) still leaves this Resume row in place -- exactly
    # the "preserve legitimate resume history" rule R1.4 was given -- so the slot stays spent
    # too; only resume_service.delete_resume ever frees it again.
    return resume_id


def parse_stored_resume(db: Session, resume_id: int, ai_provider: AIProvider) -> ResumeUploadResponse:
    """Phase 2: the AI parse -- 98-183s of it -- against a resume that is already safely stored.

    Takes an id and nothing else, which is what makes it runnable from somewhere other than the
    request that uploaded the file: a background task, or a later retry. The raw text is re-read
    from the row rather than carried in, so this needs no state handed across a process boundary
    and the student's resume text is not held in memory any longer than the upload itself needs
    it.

    Every exit is recorded on the row. On success a ResumeAnalysis is written and `parse_status`
    becomes "completed"; on a generation failure no analysis is written and it becomes "failed".
    Nothing here can un-store the resume -- rule R1.4 -- so a failed parse leaves a real resume
    the student can re-parse by uploading again.
    """
    # Read before the AI call, not only after it. When this ran inside the upload request the
    # row could not disappear between the insert and the parse; deferred, it can -- a student
    # who uploads and immediately deletes is a real sequence -- and spending three minutes of
    # model time on a resume that is already gone is work nobody will ever read.
    resume = db.get(Resume, resume_id)
    if resume is None:
        raise AIGenerationError("The resume was removed before it could be parsed.")
    raw_text = resume.raw_text or ""

    parse_failure: Optional[AIGenerationError] = None
    parsed: Optional[ParsedResume] = None
    # Outside any transaction (F12-07). The "processing" row above is already committed, so there
    # is nothing pending to lose, and the parse -- 98-183s against a real model -- no longer holds
    # a pooled connection or a PostgreSQL snapshot while it runs.
    with outside_transaction(db):
        try:
            parsed = ai_provider.generate_structured(_build_prompt(raw_text), ParsedResume)
            # Checked before the ResumeAnalysis row exists, because a leak here does not stop at the
        # student's screen: extracted_skills is what skill_matching.latest_resume_skills reads,
        # which is what the Evidence Engine, Career Twin, Placement Path and every JD match are
        # built on. A leaked "skill" persisted here would be read back for months as something
        # the student claimed about themselves.
        #
            # Raised as a generation failure so it takes the route this service already has for
            # one: parse_status becomes "failed", no analysis row is written, and the student can
            # re-upload. The field path is safe to carry in the message -- it names which field
            # failed, never what it said.
            leaked = leaking_field(parsed)
            if leaked is not None:
                raise AIGenerationError(f"Resume parse output leaked prompt scaffolding in field {leaked}")
        except AIGenerationError as exc:
            # Recorded, not handled here: writing parse_status="failed" is a database write and
            # belongs on the other side of the boundary.
            parse_failure = exc

    # Back in a transaction, on freshly read state rather than the object from before the AI call.
    resume = db.get(Resume, resume_id)
    if resume is None:
        # The profile was deleted while the AI ran. Nothing to record against.
        raise AIGenerationError("The resume was removed while it was being parsed.")

    if parse_failure is not None:
        logger.warning("Resume parsing failed for resume_id=%s: %s", resume_id, parse_failure)
        resume.parse_status = "failed"
        db.commit()
        return ResumeUploadResponse(id=resume_id, parse_status="failed", analysis=None)

    assert parsed is not None  # no failure recorded, so the parse produced output
    analysis = ResumeAnalysis(
        resume_id=resume.id,
        extracted_skills=parsed.skills,
        extracted_education=[item.model_dump() for item in parsed.education],
        extracted_experience=[item.model_dump() for item in parsed.experience],
        extracted_projects=[item.model_dump() for item in parsed.projects],
        extracted_certifications=[item.model_dump() for item in parsed.certifications],
        ats_score=parsed.ats_score,
        weak_sections=parsed.weak_sections,
        extraction_confidence=parsed.extraction_confidence,
    )
    db.add(analysis)
    resume.parse_status = "completed"
    db.commit()
    db.refresh(analysis)

    return ResumeUploadResponse(
        id=resume.id, parse_status=resume.parse_status, analysis=to_analysis_read(analysis)
    )


def process_resume_upload(
    db: Session,
    profile_id: int,
    filename: str,
    file_bytes: bytes,
    ai_provider: AIProvider,
    storage: StorageProvider,
    *,
    file_format: str = "pdf",
) -> ResumeUploadResponse:
    """Store, then parse, in one blocking call -- the original whole, unchanged in behaviour.

    The upload route no longer takes this path: it runs phase 1 and defers phase 2, so the
    student is not held for three minutes. This remains because store-then-parse-synchronously
    is still the right shape everywhere the caller genuinely wants the finished analysis before
    it continues, and because keeping the composition here means the two phases are known to
    compose -- the ordering is asserted by every existing caller rather than by a comment.
    """
    resume_id = store_resume_upload(
        db, profile_id, filename, file_bytes, storage, file_format=file_format
    )
    return parse_stored_resume(db, resume_id, ai_provider)


def read_uploaded_resume(db: Session, profile_id: int, resume_id: int) -> Optional[ResumeUploadResponse]:
    """An earlier upload as process_resume_upload would have returned it, or None.

    Used to answer a replayed upload from the Resume the first attempt created, so a lost
    response costs neither a second row nor a second parse-and-analyse pass. Re-read rather than
    cached, so the parse_status reported is whatever it is now. Ownership is re-checked here and
    never inferred from the claim.
    """
    resume = db.get(Resume, resume_id)
    if resume is None or resume.profile_id != profile_id:
        return None
    return ResumeUploadResponse(
        id=resume.id,
        parse_status=resume.parse_status,
        analysis=get_resume_analysis(db, resume.id, profile_id),
    )


def parse_state_for(resume: Resume, now: Optional[datetime.datetime] = None) -> str:
    """The honest parse state, which is `parse_status` plus the one thing a column cannot know.

    `parse_status="processing"` means "a parse was started". It cannot mean "a parse is running",
    because the process that was running it may be gone -- and since the parse was moved off the
    request, that is no longer a theoretical window. A row left at "processing" indefinitely
    would have the client polling forever against a state that will never change on its own.

    So a parse still "processing" past `idempotency.CLAIM_TIMEOUT` reads as `unconfirmed`:
    the same timeout, and the same word, that `async_operations` uses for a claim whose worker
    died, because it is the same situation and a student should not have to learn two
    vocabularies for it. Not "failed" -- the parse may have succeeded and died before writing
    it down, and a resume reported as failed when it may have parsed is worse than one reported
    as uncertain.

    Derived, never written back. The column keeps meaning exactly what it has always meant, and
    nothing here takes a write lock on a read.
    """
    if resume.parse_status != "processing":
        return resume.parse_status
    started = resume.created_at
    reference = now or datetime.datetime.now(datetime.timezone.utc)
    # Rows predating timezone-aware defaults, and SQLite's naive DATETIME round-trip, both hand
    # back a naive datetime; comparing one to an aware `now` raises. Treated as UTC, which is
    # what every writer in this codebase stores.
    if started is not None and started.tzinfo is None:
        started = started.replace(tzinfo=datetime.timezone.utc)
    if started is None or started < reference - idempotency.CLAIM_TIMEOUT:
        return async_operations.STATE_UNCONFIRMED
    return async_operations.STATE_PROCESSING


def read_parse_status(
    db: Session, profile_id: int, resume_id: int
) -> Optional[ResumeParseStatusRead]:
    """What a client polls after an upload returns 202, or None when the resume isn't theirs.

    Carries the analysis once there is one, so a client that polls to completion does not then
    need a second round trip to read what it was waiting for.
    """
    resume = db.get(Resume, resume_id)
    if resume is None or resume.profile_id != profile_id:
        return None
    state = parse_state_for(resume)
    return ResumeParseStatusRead(
        id=resume.id,
        state=state,
        detail=async_operations.detail_for(state),
        analysis=get_resume_analysis(db, resume.id, profile_id),
    )


def get_latest_resume(db: Session, profile_id: int) -> Optional[ResumeSummaryRead]:
    resume = (
        db.query(Resume)
        .filter(Resume.profile_id == profile_id)
        .order_by(Resume.id.desc())
        .first()
    )
    if resume is None:
        return None
    return ResumeSummaryRead(
        id=resume.id,
        filename=resume.original_filename,
        file_size_bytes=resume.file_size_bytes,
        parse_status=resume.parse_status,
        created_at=resume.created_at,
    )


def get_resume_analysis(db: Session, resume_id: int, profile_id: int) -> Optional[ResumeAnalysisRead]:
    resume = db.get(Resume, resume_id)
    if resume is None or resume.profile_id != profile_id:
        return None

    analysis = db.query(ResumeAnalysis).filter(ResumeAnalysis.resume_id == resume_id).first()
    if analysis is None:
        return None

    return to_analysis_read(analysis)


class ResumeFileUnavailable(Exception):
    """The Resume row exists but its bytes could not be read back from storage."""


#: Phase M2: the one place that decides what to serve `GET /resumes/{id}/file` back as. Keyed
#: off the stored object's own key suffix -- never off a client-supplied value -- since that
#: suffix is exactly what _save_upload wrote at upload time from the format the API layer
#: detected from the file's actual bytes. Unlike `_EXTRACTORS`, this has no caller-side
#: default: a suffix that is not either known value falls through to the PDF media type below,
#: which is the correct answer for every pre-M2 resume (all of which are PDFs).
_MEDIA_TYPE_BY_SUFFIX = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pdf": "application/pdf",
}


def get_resume_file(
    db: Session, resume_id: int, profile_id: int, storage: StorageProvider
) -> Optional[tuple[bytes, str, str]]:
    """Return (file_bytes, download_filename, media_type) for a resume the caller owns, else
    None.

    Ownership is checked the same way get_resume_analysis does -- the row is fetched by id and
    then rejected unless it belongs to this profile, so another student's resume_id is a plain
    404 rather than a 403 that would confirm the id exists.

    The storage key is never returned to the caller: it is an internal, randomized path, and
    handing it out would leak where uploads live. The client gets bytes, the student's own
    original filename, and the media type to label them with -- nothing else.
    """
    resume = db.get(Resume, resume_id)
    if resume is None or resume.profile_id != profile_id:
        return None

    # Before the read, and after ownership. A load from the wrong destination is not a harmless
    # miss: the key is a random path, so it almost always 404s and looks like a lost file, but
    # the one case that does not is handing a student bytes that are not theirs.
    confirm_destination(resume, storage, action="download")

    try:
        data = storage.load(resume.file_path)
    except Exception as exc:  # storage backends raise their own error types (OSError, ClientError, ...)
        # Deliberately logs the resume id but not the storage key or the exception's own
        # message, which for S3 can embed the bucket and key.
        logger.warning("Resume file unreadable for resume_id=%s: %s", resume.id, type(exc).__name__)
        raise ResumeFileUnavailable from exc

    media_type = _MEDIA_TYPE_BY_SUFFIX.get(Path(resume.file_path).suffix.lower(), "application/pdf")
    return data, resume.original_filename or "resume.pdf", media_type


def delete_resume(db: Session, resume_id: int, profile_id: int, storage: StorageProvider) -> bool:
    """PROJECT_HANDOFF.md section 6: "Provide deletion controls for user data" /
    "Protect resumes and uploaded documents" -- there was previously no way to delete an
    uploaded resume at all. Removes the DB rows and the stored file itself.

    Must clear every other FK pointing at this resume first, or the final db.commit() below
    raises IntegrityError *after* the file is already gone -- the transaction rolls back so
    the Resume row survives, but its file_path now points at nothing, and every retry hits
    the identical error: a permanently undeletable resume. resume_ats_checks.resume_id is
    NOT NULL, so those rows must be deleted outright (mirrors account_service.delete_account's
    already-correct handling of this same table). placement_paths.source_resume_id is
    nullable and is only this resume's provenance, not the roadmap's data -- deleting a whole
    PlacementPath (and the topics/progress it carries) just because its source resume was
    cleaned up would be a worse bug than the one being fixed, so that FK is nulled out
    instead of the row being deleted.

    job_search_profiles.resume_id is a third FK into this table, added later by Job Hunt and
    missed here at the time. It is nulled for the same reason as PlacementPath: the student's
    Job Hunt setup -- target role, location, work mode, declared skills -- is their own data
    and has nothing to do with which resume it was once linked to. The `resume_skills`
    provenance key goes with it, exactly as update_search_profile(clear_resume=True) does, so
    the profile never claims a signal came from a resume that no longer exists.

    **Erasure comes first, and the rows only go once it is proved.** This used to call
    `storage.delete`, catch every exception, log a warning and delete the rows regardless.
    Three things were wrong with that, and Stage B made all three visible:

    `delete` is not an erasure. On a versioned bucket a delete without a version id inserts a
    delete marker; the object stops being listed, reads answer 404, and every byte stays
    stored. The student was told their resume was deleted and it was not. `erase` is the
    contract that actually promises it -- it enumerates the key's version history, deletes each
    version and marker by id, enumerates again, and raises rather than returning if anything is
    left. Account deletion has gone through it since Stage B; this was the last path that had
    not, so the two told the student different truths about the same word.

    Swallowing the failure destroyed the last pointer. With the row gone, nothing anywhere
    recorded that the object existed -- not the database, not an outbox job. It could never be
    found again, let alone erased. So a failure now raises `ResumeErasureFailed` and the row,
    the file path and the file all stay exactly where they are, which is the same invariant the
    account-deletion outbox holds by writing the key down before deleting anything.

    The order is now erase, then mutate, which is the opposite of before and is the only safe
    order here. The FK clean-up below is destructive in its own right: it deletes this resume's
    analyses and ATS checks. Doing that first and *then* discovering the file cannot be erased
    would leave a resume whose derived data had been thrown away. Erasing first also makes the
    crash window benign rather than fatal: if the process dies between the erasure and the
    commit, the row survives pointing at an object that is already gone, and the retry calls
    `erase` again -- which reports `already_absent` on an empty history and deletes no marker,
    so the retry succeeds and adds nothing. That only holds because `erase` is idempotent, and
    it is why this order is safe rather than merely tidier.

    The `if resume.file_path` guard is defensive, not a path: the column is NOT NULL, so there
    is normally always an object to erase. It is there so that an empty string -- which the
    database permits and which no key can be -- is not handed to a provider as a key to erase.
    """
    resume = db.get(Resume, resume_id)
    if resume is None or resume.profile_id != profile_id:
        # Ownership, unchanged and still first: a resume belonging to another profile is
        # reported as absent and never reaches the erasure below.
        return False

    if resume.file_path:
        # Before the erasure, so a wrong destination costs nothing. This is the case the Stage
        # B identity guard could not see: it compared the destination recorded on a *job*
        # against the live provider, which closes the window between a deletion request and the
        # worker running, but a resume's file was written long before either.
        confirm_destination(resume, storage, action="delete")
        _erase_stored_file(storage, resume.file_path, log_ref=f"resume_id={resume.id}")

    db.query(ResumeAnalysis).filter(ResumeAnalysis.resume_id == resume.id).delete()
    db.query(ResumeAtsCheck).filter(ResumeAtsCheck.resume_id == resume.id).delete()
    # Frees the profile's R1.4 slot. Here, alongside the other FK clean-up, so it lands in the
    # same commit as the Resume row's own deletion -- after the erasure above is proven, never
    # before, matching this function's own "erase, then mutate" ordering: a failed erasure
    # raises before any of this runs, so a resume whose file could not be deleted keeps its slot.
    release_slot_for_resume(db, resume.id)
    db.query(PlacementPath).filter(PlacementPath.source_resume_id == resume.id).update(
        {PlacementPath.source_resume_id: None}
    )
    for search_profile in (
        db.query(JobSearchProfile).filter(JobSearchProfile.resume_id == resume.id).all()
    ):
        search_profile.resume_id = None
        provenance = dict(search_profile.signal_provenance or {})
        provenance.pop("resume_skills", None)
        search_profile.signal_provenance = provenance

    db.delete(resume)
    db.commit()
    return True


def _erase_stored_file(storage: StorageProvider, key: str, *, log_ref: str) -> None:
    """Permanently erase one stored file, or raise without having changed anything.

    `log_ref` identifies what is being erased for the log lines below only -- `resume_id=5` from
    `delete_resume`, or `claim_id=12 (failed upload cleanup)` from
    `_cleanup_after_storage_failure`, which has no Resume row to name because the whole point of
    that path is that one was never durably created. Never the key or anything derived from it.

    Returns only on an `ErasureOutcome`, which the provider returns only after verifying that
    no version and no delete marker of the key remains. There is no partial success and no
    best-effort path: every other ending raises.

    One refusal happens before the destructive call, and it fails closed: a provider with no
    `erase` is resolved with `getattr` rather than called directly, so a conforming-looking
    object that predates the erasure contract is refused instead of raising `AttributeError`
    from the middle of a request. Real adapters cannot reach this -- the base class supplies an
    `erase` that refuses -- but a duck-typed one can.

    The destination check is no longer here. Stage B.1 checked only whether the provider could
    state an identity at all, and said so in this docstring on the grounds that "the identity is
    read and acted on in the same breath, so there is no window to guard". That was wrong about
    where the window is. The object was written at upload time, so the gap to guard runs from
    then to now, not from this line to the next -- which is what `confirm_destination` compares,
    at the one call site in `delete_resume` that knows which resume is being deleted.
    `_cleanup_after_storage_failure`'s own call site needs no equivalent check: the object was
    written moments earlier in the same request, by the same provider instance that is about to
    erase it, so there is no gap for configuration to have drifted across. A provider that
    cannot state its destination is still refused, now as `IDENTITY_UNDETERMINABLE` rather than
    under a code of this module's own.

    Nothing in here logs the key. `resumes.file_path` (and a claim's `pending_storage_key`) are
    user-scoped paths, so `log_ref` and the erasure code carry the diagnosis instead, which is
    the same rule Stage A set for the worker's logs.
    """
    eraser = getattr(storage, "erase", None)
    if not callable(eraser):
        logger.error(
            "Storage provider %s has no version-aware erasure, so %s was not deleted",
            type(storage).__name__,
            log_ref,
        )
        raise ResumeErasureFailed(
            f"Storage provider {type(storage).__name__} cannot prove an object has been erased",
            code=ERASURE_NOT_IMPLEMENTED,
        )

    try:
        outcome = eraser(key)
    except StorageError as exc:
        # The code, not the message: the message can name a bucket, the code never does.
        logger.warning(
            "Could not erase the file for %s (%s); it was left in place",
            log_ref,
            exc.code or type(exc).__name__,
        )
        raise ResumeErasureFailed(
            f"The stored file for {log_ref} could not be erased", code=exc.code
        ) from exc

    logger.info(
        "Erased the file for %s (versioning=%s versions=%s markers=%s verified_by=%s)",
        log_ref,
        outcome.versioning,
        outcome.versions_deleted,
        outcome.markers_deleted,
        outcome.verified_by,
    )
