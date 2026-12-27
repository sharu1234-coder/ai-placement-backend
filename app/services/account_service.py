import logging

from sqlalchemy.orm import Session

from app.models.application_interview import ApplicationInterview
from app.models.application_reminder import ApplicationReminder
from app.models.arena_attempt import ArenaAttempt
from app.models.assessment import Assessment
from app.models.assessment_blueprint import AssessmentBlueprint
from app.models.assessment_result import AssessmentResult
from app.models.career_goal import CareerGoal
from app.models.career_path import CareerPath
from app.models.career_path_phase import CareerPathPhase
from app.models.career_path_project import CareerPathProject
from app.models.career_path_skill_item import CareerPathSkillItem
from app.models.career_strategy_target import CareerStrategyTarget
from app.models.certification import Certification
from app.models.company import Company
from app.models.conversation import Conversation, ConversationTurn
from app.models.education import Education
from app.models.evidence_state_snapshot import EvidenceStateSnapshot
from app.models.experience import Experience
from app.models.external_evidence_item import ExternalEvidenceItem
from app.models.external_profile_snapshot import ExternalProfileSnapshot
from app.models.interview import Interview
from app.models.interview_answer import InterviewAnswer
from app.models.interview_evaluation import InterviewEvaluation
from app.models.interview_question import InterviewQuestion
from app.models.job_alert import JobAlert, JobAlertDelivery
from app.models.job_application import JobApplication, JobApplicationStatusEvent
from app.models.job_description import JobDescription
from app.models.job_hunt_usage import JobHuntUsage
from app.models.job_listing import JobListing
from app.models.job_listing_match import JobListingMatch
from app.models.job_match import JobMatch
from app.models.job_preparation_plan import JobPreparationPlan
from app.models.job_resume_analysis import JobResumeAnalysis
from app.models.job_saved_search import JobSavedSearch
from app.models.job_search_profile import JobSearchProfile
from app.models.learning_progress import LearningProgress
from app.models.mission import Mission
from app.models.next_action_dismissal import NextActionDismissal
from app.models.notification_event import NotificationEvent
from app.models.operation_claim import OperationClaim
from app.models.password_reset_token import PasswordResetToken
from app.models.placement_alarm_challenge import PlacementAlarmChallenge
from app.models.placement_alarm_question_attempt import PlacementAlarmQuestionAttempt
from app.models.placement_path import PlacementPath
from app.models.placement_path_topic import PlacementPathTopic
from app.models.placement_strategy_snapshot import PlacementStrategySnapshot
from app.models.profile import StudentProfile
from app.models.project import Project
from app.models.project_build import ProjectBuild
from app.models.project_build_stage import ProjectBuildStage
from app.models.provider_connection import ProviderConnection
from app.models.provider_oauth_state import ProviderOAuthState
from app.models.question_attempt import QuestionAttempt
from app.models.readiness_snapshot import ReadinessSnapshot
from app.models.recruiter_attack_session import RecruiterAttackSession
from app.models.recruiter_attack_turn import RecruiterAttackTurn
from app.models.recruiter_contact import RecruiterContact
from app.models.requirement import Requirement
from app.models.resume import Resume
from app.models.resume_analysis import ResumeAnalysis
from app.models.resume_ats_check import ResumeAtsCheck
from app.models.resume_slot_claim import ResumeSlotClaim
from app.models.roadmap import Roadmap
from app.models.roadmap_task import RoadmapTask
from app.models.saved_job import SavedJob
from app.models.skill import Skill
from app.models.skill_gap import SkillGap
from app.models.subscription import Subscription
from app.models.user import User
from app.models.weakness_record import WeaknessRecord
from app.services import deletion_outbox
from app.storage.provider import StorageProvider

logger = logging.getLogger(__name__)


def delete_account(db: Session, user: User, storage: StorageProvider) -> None:
    """PROJECT_HANDOFF.md section 6 / production-readiness item 5: erase every row this
    user's data touches, not just the `users` row -- a partial delete would leave orphaned
    personal data (resumes, interview transcripts, assessment history) behind under a
    User the account owner can no longer reach or delete themselves.

    Every table below is exclusively owned by one profile (never shared across users --
    e.g. a JobDescription is only ever created for the requesting profile, see
    jd_service.parse_job_description), so deleting by profile_id/derived ids here can never
    remove another user's data.

    Ordering is a real topological sort of this schema's FK graph (verified against every
    ForeignKey(...) in app/models/, not assumed), not just "children before parents" applied
    loosely -- several tables both reference and are referenced by others:
      - assessment_blueprints has a nullable FK to job_descriptions, so it must be deleted
        before job_descriptions, but only after everything that references IT
        (placement_path_topics, career_path_skill_items, assessments) is gone.
      - placement_paths has a nullable FK to resumes, so it must be deleted before resumes.
      - interviews, roadmaps, job_matches, job_preparation_plans, requirements, and
        assessment_blueprints all reference job_descriptions, so job_descriptions can only be
        deleted once every one of those is gone.
      - job_applications (TALVIORA AI M4) has a plain FK to job_listings with no ondelete, so
        it and its own children (application_interviews, application_reminders,
        job_application_status_events) must be deleted before the manually entered
        job_listings rows a few lines below.
    This matters for a real, constraint-enforcing database (Postgres) -- SQLite's default
    unenforced FKs would silently tolerate a wrong order, which is exactly how a wrong order
    here could go undetected until it hits production.
    """
    profile = db.query(StudentProfile).filter(StudentProfile.user_id == user.id).first()

    # Phase 1 of the outbox (docs/proposal-account-deletion-outbox.md). Every storage key is
    # copied into a durable job *before* any row is deleted, and the insert and the deletes
    # below are one transaction -- so a rollback leaves both the key and the object in place,
    # and a commit leaves the obligation recorded. Nothing here calls storage.
    #
    # The outbox engages only when there is something stored to erase. With no objects there
    # is nothing for a worker to do, so the user row goes in this transaction as before and
    # the account is finished on return. That keeps the simple case simple and is why the
    # no-profile path below is unchanged.
    storage_keys = deletion_outbox.collect_storage_keys(db, profile.id) if profile else []
    request = (
        deletion_outbox.enqueue(db, original_user_id=user.id, keys=storage_keys)
        if storage_keys
        else None
    )
    if request is not None:
        # The uuid and the count only. Never a key: it is a user-scoped path.
        logger.info(
            "Account deletion request %s recorded %s object(s) for erasure",
            request.request_uuid,
            len(storage_keys),
        )

    if profile is not None:
        pid = profile.id

        # -- Leaves: tables nothing else references -------------------------------------
        db.query(ResumeAnalysis).filter(
            ResumeAnalysis.resume_id.in_(db.query(Resume.id).filter(Resume.profile_id == pid))
        ).delete(synchronize_session=False)
        db.query(ResumeAtsCheck).filter(ResumeAtsCheck.profile_id == pid).delete(synchronize_session=False)
        # M3 ATS Intelligence history (app/models/job_resume_analysis.py). Its jd_id/resume_id
        # FKs are nullable ON DELETE SET NULL (it survives its source JD/resume being deleted,
        # by design -- see that model's docstring), but profile_id itself is NOT NULL, so it
        # must be hard-deleted here rather than left to cascade; nothing else references this
        # table, so it can go anywhere in the leaves section.
        db.query(JobResumeAnalysis).filter(JobResumeAnalysis.profile_id == pid).delete(synchronize_session=False)
        # R1.4's occupancy cache (app/models/resume_slot_claim.py). Carries its own profile_id,
        # so no subquery through Resume is needed, and it must go before Resume itself below --
        # its resume_id FK is enforced, not nullable-by-convention-only.
        db.query(ResumeSlotClaim).filter(ResumeSlotClaim.profile_id == pid).delete(synchronize_session=False)
        db.query(PlacementPathTopic).filter(
            PlacementPathTopic.path_id.in_(db.query(PlacementPath.id).filter(PlacementPath.profile_id == pid))
        ).delete(synchronize_session=False)
        db.query(CareerPathPhase).filter(
            CareerPathPhase.career_path_id.in_(db.query(CareerPath.id).filter(CareerPath.profile_id == pid))
        ).delete(synchronize_session=False)
        db.query(CareerPathProject).filter(
            CareerPathProject.career_path_id.in_(db.query(CareerPath.id).filter(CareerPath.profile_id == pid))
        ).delete(synchronize_session=False)
        db.query(CareerPathSkillItem).filter(
            CareerPathSkillItem.career_path_id.in_(db.query(CareerPath.id).filter(CareerPath.profile_id == pid))
        ).delete(synchronize_session=False)
        db.query(AssessmentResult).filter(
            AssessmentResult.assessment_id.in_(db.query(Assessment.id).filter(Assessment.profile_id == pid))
        ).delete(synchronize_session=False)
        db.query(QuestionAttempt).filter(
            QuestionAttempt.assessment_id.in_(db.query(Assessment.id).filter(Assessment.profile_id == pid))
        ).delete(synchronize_session=False)
        # arena_attempts.assessment_id is NOT NULL+unique and missions.assessment_id is
        # nullable but frequently set on completion (mission_service.complete) -- both must
        # go before the `assessments` delete below or that delete raises IntegrityError the
        # moment either feature has ever been used (no FK in this schema has ondelete=CASCADE).
        db.query(ArenaAttempt).filter(ArenaAttempt.profile_id == pid).delete(synchronize_session=False)
        db.query(Mission).filter(Mission.profile_id == pid).delete(synchronize_session=False)
        # Pure leaves: profile_id-owned, referenced by nothing else in this schema.
        db.query(EvidenceStateSnapshot).filter(EvidenceStateSnapshot.profile_id == pid).delete(
            synchronize_session=False
        )
        # TALVIORA AI M4 Job Hunt OS. Additive and separate from the Job Hunt / SavedJob block
        # below (app/models/job_application.py's class docstring) -- but it must run first:
        # job_applications.job_listing_id is a plain FK with no ondelete, mirroring
        # saved_jobs.listing_id, so a manually entered listing a student applied to would
        # otherwise fail to delete under real foreign keys when the JobListing row itself is
        # removed a few lines below.
        #
        # application_interviews and application_reminders carry profile_id directly
        # (denormalized, the same reasoning job_alert_deliveries denormalizes it), so each is
        # deleted by that filter alone, before job_applications. job_application_status_events
        # has no profile_id of its own and goes through the job_applications subquery instead.
        db.query(ApplicationInterview).filter(ApplicationInterview.profile_id == pid).delete(
            synchronize_session=False
        )
        db.query(ApplicationReminder).filter(ApplicationReminder.profile_id == pid).delete(
            synchronize_session=False
        )
        db.query(JobApplicationStatusEvent).filter(
            JobApplicationStatusEvent.job_application_id.in_(
                db.query(JobApplication.id).filter(JobApplication.profile_id == pid)
            )
        ).delete(synchronize_session=False)
        db.query(JobApplication).filter(JobApplication.profile_id == pid).delete(synchronize_session=False)
        # recruiter_contacts.company_id and job_applications.company_id (already gone above)
        # are both SET NULL, so companies and recruiter_contacts have no ordering requirement
        # of their own beyond preceding the profile row at the end of this function.
        db.query(RecruiterContact).filter(RecruiterContact.profile_id == pid).delete(synchronize_session=False)
        db.query(Company).filter(Company.profile_id == pid).delete(synchronize_session=False)
        # Next Actions dismissals (subject_id is not a real foreign key -- see that model's
        # docstring), a pure leaf with no ordering requirement at all.
        db.query(NextActionDismissal).filter(NextActionDismissal.profile_id == pid).delete(
            synchronize_session=False
        )

        # Job Hunt's profile-owned rows. All reference job_listings, which is deliberately NOT
        # deleted here: a listing is public provider content shared across every student who
        # searched, so removing it would delete another user's saved job. Nothing personal
        # lives on that table -- the personal part is exactly these rows.
        #
        # Order inside this block is a real foreign-key order, not alphabetical:
        #   job_alert_deliveries -> job_alerts       (deliveries reference the alert)
        #   job_alerts           -> job_saved_searches (an alert may reference a search)
        #   saved_jobs           -> job_saved_searches (provenance FK added in a890ff066a0a)
        # so job_saved_searches has to be last of the four.
        db.query(JobListingMatch).filter(JobListingMatch.profile_id == pid).delete(
            synchronize_session=False
        )
        db.query(JobAlertDelivery).filter(JobAlertDelivery.profile_id == pid).delete(
            synchronize_session=False
        )
        db.query(JobAlert).filter(JobAlert.profile_id == pid).delete(synchronize_session=False)
        db.query(SavedJob).filter(SavedJob.profile_id == pid).delete(synchronize_session=False)
        db.query(JobSavedSearch).filter(JobSavedSearch.profile_id == pid).delete(
            synchronize_session=False
        )
        # The one exception to "job_listings is never deleted here", and it is scoped, not
        # blanket: only the rows this student typed in themselves (created_by_profile_id set),
        # never the provider rows (created_by_profile_id NULL) that other students share.
        #
        # A manually entered listing holds the student's own writing -- a company someone
        # referred them to, a description pasted out of an email -- so leaving it behind would
        # keep that text after they erased their account. It also carries a foreign key to
        # student_profiles, so leaving it would make the profile delete below fail outright.
        #
        # Last of this block because saved_jobs, job_listing_matches and job_alert_deliveries
        # all reference job_listings and have just gone.
        db.query(JobListing).filter(JobListing.created_by_profile_id == pid).delete(
            synchronize_session=False
        )
        # The Job Hunt entitlement ledger. A pure leaf -- it references student_profiles and
        # nothing references it -- so its position here is only about being before the profile
        # row itself. Deleting it is correct and is not a way around the one free search: the
        # only route to this code is the owner erasing their whole account, which takes their
        # resumes, interviews and tracker with it. (What it does mean is that the free search
        # is per account, so a new signup gets a new one; closing that would need identity
        # beyond an email address, and is flagged in the report rather than assumed.)
        db.query(JobHuntUsage).filter(JobHuntUsage.profile_id == pid).delete(
            synchronize_session=False
        )
        # Replay-safety claims (Phase 24-B). Another pure leaf, and nothing a student would
        # ever ask about: it holds only operation keys and fingerprints, no content. Deleting it
        # cannot resurrect a mutation, because the rows it protected are being erased by this
        # same deletion.
        db.query(OperationClaim).filter(OperationClaim.profile_id == pid).delete(
            synchronize_session=False
        )
        db.query(NotificationEvent).filter(NotificationEvent.profile_id == pid).delete(synchronize_session=False)
        db.query(ReadinessSnapshot).filter(ReadinessSnapshot.profile_id == pid).delete(synchronize_session=False)
        db.query(WeaknessRecord).filter(WeaknessRecord.profile_id == pid).delete(synchronize_session=False)
        # Career Strategy. Both reference student_profiles, so both must go before the profile
        # row below or the delete fails outright under real foreign keys -- and a student who
        # had merely opened the Career Strategy screen once would then be unable to delete
        # their own account.
        db.query(PlacementStrategySnapshot).filter(
            PlacementStrategySnapshot.profile_id == pid
        ).delete(synchronize_session=False)
        # Professional Presence. The two child tables are owned through provider_connections
        # rather than by profile_id directly, so they cannot be deleted by the profile filter
        # used above -- they need the same subquery shape as career_path_phases and
        # placement_path_topics, and they must both go before provider_connections itself.
        #
        # This block matters more than most for privacy rather than just referential integrity.
        # It is what makes "delete my account" actually destroy the encrypted GitHub access
        # token, everything observed from the student's public repositories, and every snapshot
        # of their external profile. Leaving any of it behind would keep a live third-party
        # credential belonging to someone who no longer has an account -- a credential nobody
        # can reach to revoke, because the only route to it was the account that just went
        # away. provider_oauth_states is included for the same reason even though its rows
        # expire on their own: an in-flight authorisation at the moment of deletion would
        # otherwise outlive the profile it is bound to.
        db.query(ExternalEvidenceItem).filter(
            ExternalEvidenceItem.connection_id.in_(
                db.query(ProviderConnection.id).filter(ProviderConnection.profile_id == pid)
            )
        ).delete(synchronize_session=False)
        db.query(ExternalProfileSnapshot).filter(
            ExternalProfileSnapshot.connection_id.in_(
                db.query(ProviderConnection.id).filter(ProviderConnection.profile_id == pid)
            )
        ).delete(synchronize_session=False)
        db.query(ProviderConnection).filter(ProviderConnection.profile_id == pid).delete(
            synchronize_session=False
        )
        db.query(ProviderOAuthState).filter(ProviderOAuthState.profile_id == pid).delete(
            synchronize_session=False
        )
        # recruiter_attack_turns.session_id and project_build_stages.build_id must go before
        # their respective parents (recruiter_attack_sessions, project_builds) below.
        db.query(RecruiterAttackTurn).filter(
            RecruiterAttackTurn.session_id.in_(
                db.query(RecruiterAttackSession.id).filter(RecruiterAttackSession.profile_id == pid)
            )
        ).delete(synchronize_session=False)
        db.query(ProjectBuildStage).filter(
            ProjectBuildStage.build_id.in_(db.query(ProjectBuild.id).filter(ProjectBuild.profile_id == pid))
        ).delete(synchronize_session=False)
        db.query(InterviewAnswer).filter(
            InterviewAnswer.interview_question_id.in_(
                db.query(InterviewQuestion.id).filter(
                    InterviewQuestion.interview_id.in_(db.query(Interview.id).filter(Interview.profile_id == pid))
                )
            )
        ).delete(synchronize_session=False)
        db.query(InterviewEvaluation).filter(
            InterviewEvaluation.interview_id.in_(db.query(Interview.id).filter(Interview.profile_id == pid))
        ).delete(synchronize_session=False)
        # learning_progress.roadmap_task_id references roadmap_tasks, so it must go before
        # the delete below. Its own profile_id is NOT NULL, so omitting it would not merely
        # leave a student's reading history behind after they deleted their account -- it would
        # make the student_profiles delete at the end fail outright. The resources it points at
        # are shared reference data a maintainer curated and are deliberately not touched here:
        # one student leaving does not withdraw a resource from everybody else.
        db.query(LearningProgress).filter(LearningProgress.profile_id == pid).delete(
            synchronize_session=False
        )
        db.query(RoadmapTask).filter(
            RoadmapTask.roadmap_id.in_(db.query(Roadmap.id).filter(Roadmap.profile_id == pid))
        ).delete(synchronize_session=False)
        db.query(SkillGap).filter(
            SkillGap.job_match_id.in_(db.query(JobMatch.id).filter(JobMatch.profile_id == pid))
        ).delete(synchronize_session=False)
        db.query(Requirement).filter(
            Requirement.jd_id.in_(db.query(JobDescription.id).filter(JobDescription.profile_id == pid))
        ).delete(synchronize_session=False)
        db.query(JobPreparationPlan).filter(JobPreparationPlan.profile_id == pid).delete(
            synchronize_session=False
        )
        db.query(PlacementAlarmQuestionAttempt).filter(
            PlacementAlarmQuestionAttempt.challenge_id.in_(
                db.query(PlacementAlarmChallenge.id).filter(PlacementAlarmChallenge.profile_id == pid)
            )
        ).delete(synchronize_session=False)

        # -- InterviewQuestion: deleted only after InterviewAnswer (above) is gone -------
        db.query(InterviewQuestion).filter(
            InterviewQuestion.interview_id.in_(db.query(Interview.id).filter(Interview.profile_id == pid))
        ).delete(synchronize_session=False)

        # -- conversation_turns, then conversations: the unified voice transcript store added
        # with the realtime voice agent. Turns first, because there is no DB-level cascade
        # between them (conversation_history.delete_conversation deletes turns first for the
        # same reason).
        #
        # Their position is forced from both sides. `conversations.interview_id` nullably
        # references `interviews.id`, so they must precede the Interview delete immediately
        # below; and `conversations.profile_id` is NOT NULL, so omitting them would not merely
        # leave a student's spoken transcripts behind -- it would make the student_profiles
        # delete at the end of this function fail outright with a foreign-key violation, which
        # is to say account deletion would be broken for every student who had ever held a
        # voice session. -------------------------------------------------------------------
        db.query(ConversationTurn).filter(
            ConversationTurn.conversation_id.in_(
                db.query(Conversation.id).filter(Conversation.profile_id == pid)
            )
        ).delete(synchronize_session=False)
        db.query(Conversation).filter(Conversation.profile_id == pid).delete(
            synchronize_session=False
        )

        # -- Mid-level: referenced by the leaves above, and themselves reference resumes/
        # assessment_blueprints/job_descriptions below -- must go before those parents. ----
        db.query(PlacementPath).filter(PlacementPath.profile_id == pid).delete(synchronize_session=False)
        db.query(CareerPath).filter(CareerPath.profile_id == pid).delete(synchronize_session=False)
        db.query(Assessment).filter(Assessment.profile_id == pid).delete(synchronize_session=False)
        db.query(Interview).filter(Interview.profile_id == pid).delete(synchronize_session=False)
        db.query(Roadmap).filter(Roadmap.profile_id == pid).delete(synchronize_session=False)
        db.query(JobMatch).filter(JobMatch.profile_id == pid).delete(synchronize_session=False)

        # -- career_goals: nothing references it, and it nullably references job_descriptions,
        # so it only has to precede that delete below. Its profile_id is NOT NULL, which is why
        # omitting it would not merely orphan rows -- it would make the student_profiles delete
        # at the end fail outright. -----------------------------------------------------------
        db.query(CareerGoal).filter(CareerGoal.profile_id == pid).delete(synchronize_session=False)

        # -- recruiter_attack_sessions: its own turns are gone (leaves, above); must precede
        # project_builds below since source_project_build_id nullably references it. ---------
        db.query(RecruiterAttackSession).filter(RecruiterAttackSession.profile_id == pid).delete(
            synchronize_session=False
        )
        # -- project_builds: its own stages are gone and recruiter_attack_sessions no longer
        # references it (both above). -------------------------------------------------------
        db.query(ProjectBuild).filter(ProjectBuild.profile_id == pid).delete(synchronize_session=False)

        # -- assessment_blueprints: must follow everything that references it
        # (placement_path_topics, career_path_skill_items, assessments -- all deleted above)
        # and precede job_descriptions (which it nullably references). ---------------------
        db.query(AssessmentBlueprint).filter(AssessmentBlueprint.profile_id == pid).delete(
            synchronize_session=False
        )

        # -- job_search_profiles: nullably references BOTH resumes and roles, so it has to go
        # before the resumes delete below for the same reason placement_paths does. Its own
        # dependants (job_listing_matches, saved_jobs, job_saved_searches) are already gone
        # above -- though none of them actually reference this table, they are all keyed to
        # the profile directly. ---------------------------------------------------------------
        db.query(JobSearchProfile).filter(JobSearchProfile.profile_id == pid).delete(
            synchronize_session=False
        )

        # -- resumes: must follow placement_paths (nullable FK into resumes) and the resume-
        # owned leaves above.
        #
        # File deletion used to happen here, inside this transaction, and the whole account
        # deletion was abandoned if storage was unreachable. That held the invariant -- never
        # destroy the last pointer to an object that is still there -- but it made a user's
        # ability to leave depend on a bucket being up.
        #
        # The keys are now in `deletion_jobs`, inserted above in this same transaction, so the
        # pointer survives the delete below and the erasure is the worker's obligation. The
        # invariant is unchanged; what moved is where the pointer lives. No storage call
        # happens in this function at all, which is why `storage` is no longer used here.
        db.query(Resume).filter(Resume.profile_id == pid).delete(synchronize_session=False)

        # -- job_descriptions: must follow every one of requirements, job_preparation_plans,
        # job_matches, assessment_blueprints, interviews, and roadmaps (all deleted above). -
        db.query(JobDescription).filter(JobDescription.profile_id == pid).delete(synchronize_session=False)

        # -- placement_alarm_challenges: follows its own question-attempt leaf above. -------
        db.query(PlacementAlarmChallenge).filter(PlacementAlarmChallenge.profile_id == pid).delete(
            synchronize_session=False
        )

        # -- Standalone profile-owned tables: no incoming or outgoing FKs to anything else
        # deleted in this function. --------------------------------------------------------
        # career_strategy_targets: profile_id is NOT NULL with no ondelete, so under real
        # foreign keys the `db.delete(profile)` below raises IntegrityError the moment a
        # student has ever added a comparison role -- they could then never delete their own
        # account (a 500, and the rollback leaves the account intact). Nothing references this
        # table, so its only ordering requirement is to precede the profile row.
        #
        # It holds no state of its own beyond (profile, role, position) -- every evidence-coverage
        # figure is recomputed by the same deterministic engine -- so removing it destroys no
        # history that existed anywhere else.
        db.query(CareerStrategyTarget).filter(CareerStrategyTarget.profile_id == pid).delete(
            synchronize_session=False
        )
        db.query(Subscription).filter(Subscription.profile_id == pid).delete(synchronize_session=False)
        db.query(Education).filter(Education.profile_id == pid).delete(synchronize_session=False)
        db.query(Certification).filter(Certification.profile_id == pid).delete(synchronize_session=False)
        db.query(Experience).filter(Experience.profile_id == pid).delete(synchronize_session=False)
        db.query(Skill).filter(Skill.profile_id == pid).delete(synchronize_session=False)
        db.query(Project).filter(Project.profile_id == pid).delete(synchronize_session=False)

        db.delete(profile)

    # PasswordResetToken is keyed to the user directly (not the profile), and issued during
    # login/signup before onboarding ever creates a StudentProfile row -- so this must run
    # unconditionally, not nested inside `if profile is not None`.
    db.query(PasswordResetToken).filter(PasswordResetToken.user_id == user.id).delete(synchronize_session=False)

    if request is None:
        # Nothing is stored, so there is no obligation to outlive this transaction.
        db.delete(user)
    else:
        # The row stays until the last object is gone, but grants nothing: the token version
        # bump kills every issued access token, refresh token and open WebSocket, and the
        # identifying columns are overwritten. The worker deletes it when the request closes.
        deletion_outbox.revoke_access(db, user)
        deletion_outbox.minimise(db, user)
    db.commit()
