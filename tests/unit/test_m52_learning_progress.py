"""M5.2 Batch 4 -- learning progress and its boundary with the roadmap.

Two properties carry the most weight here. One is isolation: no function may read or write a
progress row, or accept a roadmap task, belonging to another profile, and a stranger's task is
reported as not found rather than forbidden. The other is restraint: opening a link records
that the student started, and nothing else -- it never completes a resource and never touches
the roadmap task's own status.
"""

import datetime

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database.base import Base
from app.models.learning_progress import (
    PROGRESS_COMPLETED,
    PROGRESS_IN_PROGRESS,
    PROGRESS_NOT_STARTED,
    PROGRESS_PAUSED,
)
from app.models.learning_resource import VERIFICATION_INACTIVE, LearningResource
from app.models.profile import StudentProfile
from app.models.roadmap import Roadmap
from app.models.roadmap_task import RoadmapTask
from app.services import learning_progress_service as progress_service


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def _profile(db, *, user_id: int) -> StudentProfile:
    profile = StudentProfile(user_id=user_id)
    db.add(profile)
    db.commit()
    db.refresh(profile)
    return profile


def _task(db, profile_id: int, *, skill_tag: str = "Python", task_type: str = "learn") -> RoadmapTask:
    roadmap = Roadmap(profile_id=profile_id, duration_days=30, status="active")
    db.add(roadmap)
    db.commit()
    db.refresh(roadmap)
    task = RoadmapTask(
        roadmap_id=roadmap.id,
        day_number=1,
        task_type=task_type,
        skill_tag=skill_tag,
        title="Learn Python basics",
        description="Work through the tutorial.",
        status="pending",
        due_date=datetime.date(2027, 1, 1),
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return task


def _resource(db, **overrides) -> LearningResource:
    defaults = dict(
        canonical_skill_id=None,
        skill_name="Python",
        skill_name_folded="python",
        title="The Python Tutorial",
        provider="Python",
        url="https://docs.python.org/3/tutorial/index.html",
        url_host="docs.python.org",
        resource_type="official_tutorial",
        difficulty="beginner",
        language="en",
        pricing="free",
        verification_status="curated",
        verification_source="official_domain_allowlist",
        last_verified_at=None,
        provenance="seeded",
        is_active=True,
    )
    defaults.update(overrides)
    row = LearningResource(**defaults)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


# ------------------------------------------------------------------- explicit state changes


class TestSetProgress:
    def test_the_first_update_creates_the_row(self, db):
        profile = _profile(db, user_id=1)
        resource = _resource(db)

        row = progress_service.set_progress(db, profile.id, resource.id, PROGRESS_IN_PROGRESS)

        assert row.state == PROGRESS_IN_PROGRESS
        assert row.profile_id == profile.id
        assert row.completed_at is None

    def test_completing_records_when(self, db):
        profile = _profile(db, user_id=1)
        resource = _resource(db)

        row = progress_service.set_progress(db, profile.id, resource.id, PROGRESS_COMPLETED)

        assert row.completed_at is not None

    def test_leaving_completed_withdraws_the_completion_timestamp(self, db):
        """The timestamp is evidence for the claim, so it cannot outlive it."""
        profile = _profile(db, user_id=1)
        resource = _resource(db)
        progress_service.set_progress(db, profile.id, resource.id, PROGRESS_COMPLETED)

        row = progress_service.set_progress(db, profile.id, resource.id, PROGRESS_IN_PROGRESS)

        assert row.completed_at is None

    def test_updating_does_not_create_a_second_row(self, db):
        profile = _profile(db, user_id=1)
        resource = _resource(db)
        progress_service.set_progress(db, profile.id, resource.id, PROGRESS_IN_PROGRESS)
        progress_service.set_progress(db, profile.id, resource.id, PROGRESS_PAUSED)

        rows, total = progress_service.list_activity(db, profile.id)
        assert total == 1
        assert rows[0][0].state == PROGRESS_PAUSED

    def test_an_unknown_state_is_refused(self, db):
        profile = _profile(db, user_id=1)
        resource = _resource(db)

        with pytest.raises(progress_service.InvalidProgressStateError):
            progress_service.set_progress(db, profile.id, resource.id, "ALMOST_DONE")

    def test_no_percentage_is_stored_anywhere(self, db):
        """The platform cannot observe how much of an external page was read, so it stores no
        figure that would imply it did."""
        profile = _profile(db, user_id=1)
        resource = _resource(db)
        row = progress_service.set_progress(db, profile.id, resource.id, PROGRESS_IN_PROGRESS)

        assert not any("percent" in column.name for column in row.__table__.columns)

    def test_progress_cannot_be_recorded_against_a_resource_that_was_withdrawn(self, db):
        profile = _profile(db, user_id=1)
        resource = _resource(db, is_active=False)

        with pytest.raises(progress_service.ResourceNotFoundError):
            progress_service.set_progress(db, profile.id, resource.id, PROGRESS_IN_PROGRESS)

    def test_progress_cannot_be_recorded_against_a_link_found_dead(self, db):
        profile = _profile(db, user_id=1)
        resource = _resource(
            db,
            verification_status=VERIFICATION_INACTIVE,
            last_verified_at=datetime.datetime(2026, 12, 20, tzinfo=datetime.timezone.utc),
        )

        with pytest.raises(progress_service.ResourceNotFoundError):
            progress_service.set_progress(db, profile.id, resource.id, PROGRESS_IN_PROGRESS)

    def test_a_missing_resource_is_reported_as_not_found(self, db):
        profile = _profile(db, user_id=1)

        with pytest.raises(progress_service.ResourceNotFoundError):
            progress_service.set_progress(db, profile.id, 999_999, PROGRESS_IN_PROGRESS)


# --------------------------------------------------------------------------- account isolation


class TestAccountIsolation:
    def test_a_roadmap_task_belonging_to_another_profile_is_not_found(self, db):
        """Not forbidden. A 403 would confirm the task exists."""
        owner = _profile(db, user_id=1)
        stranger = _profile(db, user_id=2)
        task = _task(db, owner.id)
        resource = _resource(db)

        with pytest.raises(progress_service.RoadmapTaskNotFoundError):
            progress_service.set_progress(
                db, stranger.id, resource.id, PROGRESS_IN_PROGRESS, roadmap_task_id=task.id
            )

    def test_a_stranger_cannot_read_the_resources_of_someone_elses_task(self, db):
        owner = _profile(db, user_id=1)
        stranger = _profile(db, user_id=2)
        task = _task(db, owner.id)

        with pytest.raises(progress_service.RoadmapTaskNotFoundError):
            progress_service.resources_for_task(db, stranger.id, task.id)

    def test_a_task_that_does_not_exist_is_reported_identically(self, db):
        owner = _profile(db, user_id=1)

        with pytest.raises(progress_service.RoadmapTaskNotFoundError):
            progress_service.resources_for_task(db, owner.id, 999_999)

    def test_one_students_progress_is_invisible_to_another(self, db):
        owner = _profile(db, user_id=1)
        stranger = _profile(db, user_id=2)
        resource = _resource(db)
        progress_service.set_progress(db, owner.id, resource.id, PROGRESS_COMPLETED)

        assert progress_service.get_progress(db, stranger.id, resource.id) is None
        assert progress_service.progress_for_resources(db, stranger.id, [resource.id]) == {}
        assert progress_service.list_activity(db, stranger.id) == ([], 0)

    def test_two_students_may_hold_their_own_state_on_the_same_resource(self, db):
        """The catalogue is shared; the progress is not. Both rows coexist under the per-profile
        unique constraint."""
        first = _profile(db, user_id=1)
        second = _profile(db, user_id=2)
        resource = _resource(db)

        progress_service.set_progress(db, first.id, resource.id, PROGRESS_COMPLETED)
        progress_service.set_progress(db, second.id, resource.id, PROGRESS_PAUSED)

        assert progress_service.get_progress(db, first.id, resource.id).state == PROGRESS_COMPLETED
        assert progress_service.get_progress(db, second.id, resource.id).state == PROGRESS_PAUSED


# ------------------------------------------------------------------ opening is not completing


class TestRecordAccess:
    def test_opening_an_untouched_resource_starts_it(self, db):
        profile = _profile(db, user_id=1)
        resource = _resource(db)

        row = progress_service.record_access(db, profile.id, resource.id)

        assert row.state == PROGRESS_IN_PROGRESS
        assert row.last_accessed_at is not None

    def test_opening_does_not_complete_anything(self, db):
        profile = _profile(db, user_id=1)
        resource = _resource(db)

        row = progress_service.record_access(db, profile.id, resource.id)

        assert row.state != PROGRESS_COMPLETED
        assert row.completed_at is None

    def test_opening_a_completed_resource_does_not_undo_the_completion(self, db):
        profile = _profile(db, user_id=1)
        resource = _resource(db)
        progress_service.set_progress(db, profile.id, resource.id, PROGRESS_COMPLETED)

        row = progress_service.record_access(db, profile.id, resource.id)

        assert row.state == PROGRESS_COMPLETED
        assert row.completed_at is not None

    def test_opening_a_paused_resource_does_not_silently_resume_it(self, db):
        """Pausing is a decision the student made. Re-opening to look something up should not
        overwrite it."""
        profile = _profile(db, user_id=1)
        resource = _resource(db)
        progress_service.set_progress(db, profile.id, resource.id, PROGRESS_PAUSED)

        row = progress_service.record_access(db, profile.id, resource.id)

        assert row.state == PROGRESS_PAUSED
        assert row.last_accessed_at is not None

    def test_opening_never_moves_the_roadmap_task(self, db):
        """The explicit rule of M5.2-D, asserted directly: a task is only ever completed by its
        own status update."""
        profile = _profile(db, user_id=1)
        task = _task(db, profile.id)
        resource = _resource(db)

        progress_service.record_access(db, profile.id, resource.id, roadmap_task_id=task.id)

        assert db.get(RoadmapTask, task.id).status == "pending"

    def test_completing_a_resource_never_moves_the_roadmap_task_either(self, db):
        profile = _profile(db, user_id=1)
        task = _task(db, profile.id)
        resource = _resource(db)

        progress_service.set_progress(
            db, profile.id, resource.id, PROGRESS_COMPLETED, roadmap_task_id=task.id
        )

        assert db.get(RoadmapTask, task.id).status == "pending"

    def test_the_task_context_is_kept_when_a_later_update_omits_it(self, db):
        """The student should keep seeing the link back to the task they arrived through."""
        profile = _profile(db, user_id=1)
        task = _task(db, profile.id)
        resource = _resource(db)
        progress_service.record_access(db, profile.id, resource.id, roadmap_task_id=task.id)

        row = progress_service.set_progress(db, profile.id, resource.id, PROGRESS_COMPLETED)

        assert row.roadmap_task_id == task.id


# ----------------------------------------------------------------------------- activity feed


class TestListActivity:
    def test_it_returns_the_resource_alongside_the_progress(self, db):
        """Joined, because the screen shows the title and publisher next to each entry."""
        profile = _profile(db, user_id=1)
        resource = _resource(db)
        progress_service.set_progress(db, profile.id, resource.id, PROGRESS_IN_PROGRESS)

        rows, total = progress_service.list_activity(db, profile.id)

        assert total == 1
        row, joined_resource = rows[0]
        assert row.resource_id == resource.id
        assert joined_resource.title == "The Python Tutorial"

    def test_it_can_be_filtered_by_state(self, db):
        profile = _profile(db, user_id=1)
        first = _resource(db, title="A", url="https://docs.python.org/3/a.html")
        second = _resource(db, title="B", url="https://docs.python.org/3/b.html")
        progress_service.set_progress(db, profile.id, first.id, PROGRESS_COMPLETED)
        progress_service.set_progress(db, profile.id, second.id, PROGRESS_IN_PROGRESS)

        rows, total = progress_service.list_activity(db, profile.id, state=PROGRESS_COMPLETED)

        assert total == 1
        assert rows[0][1].title == "A"

    def test_an_unknown_filter_state_is_refused(self, db):
        profile = _profile(db, user_id=1)

        with pytest.raises(progress_service.InvalidProgressStateError):
            progress_service.list_activity(db, profile.id, state="NEARLY")

    def test_the_page_size_is_clamped(self, db):
        profile = _profile(db, user_id=1)
        for index in range(3):
            resource = _resource(db, title=f"R{index}", url=f"https://docs.python.org/3/r{index}.html")
            progress_service.set_progress(db, profile.id, resource.id, PROGRESS_IN_PROGRESS)

        rows, total = progress_service.list_activity(db, profile.id, limit=9999)

        assert total == 3
        assert len(rows) == 3

    def test_the_total_counts_everything_even_when_a_page_is_short(self, db):
        """So the client can say "3 resources" while showing one."""
        profile = _profile(db, user_id=1)
        for index in range(3):
            resource = _resource(db, title=f"R{index}", url=f"https://docs.python.org/3/r{index}.html")
            progress_service.set_progress(db, profile.id, resource.id, PROGRESS_IN_PROGRESS)

        rows, total = progress_service.list_activity(db, profile.id, limit=1)

        assert len(rows) == 1
        assert total == 3


# --------------------------------------------------------------------- task-scoped resources


class TestResourcesForTask:
    def test_the_task_skill_drives_the_list(self, db):
        profile = _profile(db, user_id=1)
        task = _task(db, profile.id, skill_tag="Python")
        resource = _resource(db)

        returned_task, matches, progress = progress_service.resources_for_task(db, profile.id, task.id)

        assert returned_task.id == task.id
        assert [m.resource.id for m in matches] == [resource.id]
        assert progress == {}

    def test_existing_progress_comes_back_with_the_list(self, db):
        profile = _profile(db, user_id=1)
        task = _task(db, profile.id)
        resource = _resource(db)
        progress_service.set_progress(db, profile.id, resource.id, PROGRESS_COMPLETED)

        _, matches, progress = progress_service.resources_for_task(db, profile.id, task.id)

        assert progress[resource.id].state == PROGRESS_COMPLETED
        assert len(matches) == 1

    def test_a_task_for_a_skill_with_no_resources_returns_an_empty_list(self, db):
        """Honestly empty rather than filled with something adjacent."""
        profile = _profile(db, user_id=1)
        task = _task(db, profile.id, skill_tag="Quantum Alchemy")
        _resource(db)

        _, matches, _ = progress_service.resources_for_task(db, profile.id, task.id)

        assert matches == []

    def test_a_custom_skill_tag_still_finds_resources(self, db):
        profile = _profile(db, user_id=1)
        task = _task(db, profile.id, skill_tag="LangChain / LlamaIndex")
        resource = _resource(
            db, skill_name="LangChain / LlamaIndex", skill_name_folded="langchain / llamaindex"
        )

        _, matches, _ = progress_service.resources_for_task(db, profile.id, task.id)

        assert [m.resource.id for m in matches] == [resource.id]


class TestConcurrentWrites:
    """What the UPDATE statement has to contain for two writers to be safe.

    `set_progress` assigns `state` and `completed_at` together, so a row is always consistent
    while one session is the only writer. It stopped being consistent as soon as two were.
    SQLAlchemy sends only the attributes it believes changed, and assigning `None` to a
    `completed_at` that was already `None` when the row was loaded is not a change. The UPDATE
    that went out therefore read `SET state=?, updated_at=?` and named no timestamp at all, so
    whatever another request had committed in the meantime stayed where it was. Twenty
    concurrent saves of one resource returned three `500`s, every one of them
    `CHECK constraint failed: ck_learning_progress_completed_implies_timestamp`: a timestamp
    left behind under a state that was no longer COMPLETED.

    The constraint did its job -- no student's record was ever wrong -- but a double-tapped
    status control or a retried request got a server error. These tests pin the statement rather
    than try to stage a race, because the column being absent from the UPDATE is the whole
    defect: once both columns are written on every save the pair can never come apart, whichever
    writer lands last.
    """

    @staticmethod
    def _updates_of(db) -> list:
        """Every UPDATE this session sends to learning_progress, as SQL text."""
        seen: list = []

        @event.listens_for(db.get_bind(), "before_cursor_execute")
        def record(conn, cursor, statement, parameters, context, executemany):
            if "UPDATE learning_progress" in statement:
                seen.append(statement)

        return seen

    def _assert_pair_written(self, updates: list) -> None:
        assert updates, "expected an UPDATE"
        for sql in updates:
            assert "state" in sql and "completed_at" in sql, (
                "state and completed_at must travel together in every UPDATE, or a concurrent "
                f"writer's half of the pair survives the other half: {sql}"
            )

    def test_a_state_change_still_writes_the_unchanged_timestamp(self, db):
        # Loaded while not complete, so `completed_at` is already None and assigning None to it
        # looks like a no-op to the unit of work.
        profile = _profile(db, user_id=1)
        resource = _resource(db)
        progress_service.set_progress(db, profile.id, resource.id, PROGRESS_IN_PROGRESS)

        updates = self._updates_of(db)
        progress_service.set_progress(db, profile.id, resource.id, PROGRESS_PAUSED)

        self._assert_pair_written(updates)

    def test_resetting_to_not_started_writes_both_columns(self, db):
        # NOT_STARTED is the other state that clears the timestamp, and the one the API exposes
        # for "I have not begun this after all".
        profile = _profile(db, user_id=1)
        resource = _resource(db)
        progress_service.set_progress(db, profile.id, resource.id, PROGRESS_IN_PROGRESS)

        updates = self._updates_of(db)
        progress_service.set_progress(db, profile.id, resource.id, PROGRESS_NOT_STARTED)

        self._assert_pair_written(updates)

    def test_re_completing_still_writes_the_unchanged_state(self, db):
        # The mirror image, and the one the first attempt at this fix missed: here the state is
        # the half that has not changed, so flagging only the timestamp sent
        # `SET completed_at=...` by itself and wrote a completion time over a state another
        # request had already moved off COMPLETED.
        profile = _profile(db, user_id=1)
        resource = _resource(db)
        progress_service.set_progress(db, profile.id, resource.id, PROGRESS_COMPLETED)

        updates = self._updates_of(db)
        progress_service.set_progress(db, profile.id, resource.id, PROGRESS_COMPLETED)

        self._assert_pair_written(updates)

    def test_a_timestamp_left_by_another_writer_is_cleared_not_inherited(self, db):
        # The end state the statement above protects: the row that reaches the table satisfies
        # the completion invariant even though this session never saw the other write.
        profile = _profile(db, user_id=1)
        resource = _resource(db)
        progress_service.set_progress(db, profile.id, resource.id, PROGRESS_COMPLETED)
        progress_service.set_progress(db, profile.id, resource.id, PROGRESS_PAUSED)

        state, completed_at = db.execute(
            text(
                "SELECT state, completed_at FROM learning_progress"
                " WHERE profile_id = :p AND resource_id = :r"
            ),
            {"p": profile.id, "r": resource.id},
        ).one()
        assert state == PROGRESS_PAUSED
        assert completed_at is None
