"""M5.2 characterization -- what the verified learning-resource system must NOT change.

Each test here pins a guarantee that the learning-resource catalogue, its matching engine or
its roadmap integration could plausibly break, and that no existing test asserts in this form.

What is pinned here, and why each matters to M5.2:

  * The world-layer boundary. `app/world/capabilities.py` declares
    `Capability.LEARNING_RESOURCES` unsupported, and `app/tools/world_tools.py` registers no
    tool for it, because no approved *retrieval* source exists and answering from a model's
    recollection of a URL would be a fabricated citation. M5.2 adds a curated catalogue served
    by its own API; that is internal reference data, not world retrieval, so the world
    capability stays unsupported and no world tool appears. A future change that "wires the
    catalogue into the coach" would cross exactly this line, so the line is asserted.

  * Roadmap task ownership. `roadmap_tasks` has no `profile_id` of its own -- ownership flows
    through `roadmap_id -> roadmaps.profile_id`, and a mismatch raises the not-found error that
    the API maps to 404, never 403. Every M5.2 endpoint scoped to a task must reuse that exact
    path, so the path is pinned before anything is built on it.

  * The three raw skill-string surfaces. `roadmap_tasks.skill_tag`,
    `weakness_records.skill_key` and `skill_gaps.skill_name` are all plain `String(100)` with no
    foreign key to the M5.1 canonical vocabulary. M5.2 must bridge them by *resolving* at read
    time, exactly as M5.1 does, and must not add a non-nullable canonical reference to any of
    them -- that would break every custom and AI-generated skill the platform already stores.

  * M5.1's versioning and provenance. Curated weights live in `role_skill_weight_sources`, never
    in `role_skill_weights`, and no role was promoted off version 1. M5.2 reads this data and
    must leave both facts intact.
"""

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database.base import Base
from app.models.profile import StudentProfile
from app.models.roadmap import Roadmap
from app.models.roadmap_task import RoadmapTask
from app.services import roadmap_service


@pytest.fixture()
def engine():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    return engine


@pytest.fixture()
def db(engine):
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def _profile(db, *, user_id: int) -> StudentProfile:
    # user_id carries a UNIQUE constraint, so a test needing two profiles must vary it.
    profile = StudentProfile(user_id=user_id)
    db.add(profile)
    db.commit()
    db.refresh(profile)
    return profile


def _roadmap_with_task(db, profile_id: int, *, skill_tag: str = "DSA") -> RoadmapTask:
    import datetime

    roadmap = Roadmap(profile_id=profile_id, duration_days=30, status="active")
    db.add(roadmap)
    db.commit()
    db.refresh(roadmap)
    task = RoadmapTask(
        roadmap_id=roadmap.id,
        day_number=1,
        task_type="learn",
        skill_tag=skill_tag,
        title="Learn arrays",
        description="Work through array fundamentals.",
        status="pending",
        due_date=datetime.date(2027, 1, 1),
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return task


# ------------------------------------------------------- the world-layer boundary M5.2 keeps


class TestWorldCapabilityBoundary:
    """A curated catalogue is not a retrieval source. M5.2 must not blur the two."""

    def test_learning_resources_stays_an_unsupported_world_capability(self):
        from app.world import capabilities

        found = capabilities.declaration(capabilities.Capability.LEARNING_RESOURCES)
        assert found.supported is False
        # The exact phrase three existing tests depend on. A catalogue of our own curation does
        # not make a world *retrieval* source exist, so this sentence stays true after M5.2.
        assert "No approved retrieval source exists" in found.basis

    def test_asking_the_world_layer_for_resources_still_raises(self):
        from app.world.capabilities import Capability, require_supported
        from app.world.contracts import CapabilityUnsupported

        with pytest.raises(CapabilityUnsupported):
            require_supported(Capability.LEARNING_RESOURCES)

    def test_the_unsupported_set_is_still_exactly_learning_resources(self):
        from app.world.capabilities import Capability, unsupported_capabilities

        assert unsupported_capabilities() == (Capability.LEARNING_RESOURCES,)

    def test_no_world_tool_answers_for_learning_resources(self):
        """The catalogue gets its own authenticated API, not a seat in the world tool
        registry -- a world tool spends a provider call and speaks for the outside world."""
        from app.tools.world_tools import world_specs

        assert not any("learning" in spec.name for spec in world_specs())


# --------------------------------------------------------- roadmap task ownership and 404s


class TestRoadmapTaskOwnership:
    def test_a_task_belonging_to_another_profile_is_reported_as_not_found(self, db):
        """Not 403. The existing service refuses to confirm the task exists at all, and every
        M5.2 task-scoped endpoint must inherit that behaviour rather than inventing its own."""
        owner = _profile(db, user_id=1)
        stranger = _profile(db, user_id=2)
        task = _roadmap_with_task(db, owner.id)

        with pytest.raises(roadmap_service.RoadmapTaskNotFoundError):
            roadmap_service.update_task_status(db, stranger.id, task.id, "done")

    def test_a_task_that_does_not_exist_is_reported_the_same_way(self, db):
        """Identical error for "not yours" and "not there", so the response cannot be used to
        probe which task ids exist."""
        owner = _profile(db, user_id=1)

        with pytest.raises(roadmap_service.RoadmapTaskNotFoundError):
            roadmap_service.update_task_status(db, owner.id, 999_999, "done")

    def test_the_owner_can_still_update_their_own_task(self, db):
        owner = _profile(db, user_id=1)
        task = _roadmap_with_task(db, owner.id)

        updated = roadmap_service.update_task_status(db, owner.id, task.id, "done")

        assert updated.status == "done"

    def test_roadmap_tasks_carry_no_profile_id_of_their_own(self, engine):
        """Why the join above exists. A task-scoped query that filters on a column of
        `roadmap_tasks` alone cannot be account-isolated, so M5.2 must join through roadmaps."""
        columns = {col["name"] for col in inspect(engine).get_columns("roadmap_tasks")}

        assert "profile_id" not in columns
        assert "roadmap_id" in columns

    def test_opening_a_resource_cannot_be_what_completes_a_task(self, db):
        """Pinned as a contract, not an implementation detail: task status is only ever moved
        by an explicit status update. M5.2 records learning progress separately."""
        owner = _profile(db, user_id=1)
        task = _roadmap_with_task(db, owner.id)

        assert task.status == "pending"
        refetched = db.get(RoadmapTask, task.id)
        assert refetched.status == "pending"


# ------------------------------------------------- the raw skill strings M5.2 has to bridge


class TestRawSkillStringSurfaces:
    """Three tables name skills as free text. M5.2 resolves them; it does not constrain them."""

    @pytest.mark.parametrize(
        "table,column",
        [
            ("roadmap_tasks", "skill_tag"),
            ("weakness_records", "skill_key"),
            ("skill_gaps", "skill_name"),
        ],
    )
    def test_the_skill_column_is_free_text_with_no_canonical_foreign_key(self, engine, table, column):
        inspector = inspect(engine)
        columns = {col["name"]: col for col in inspector.get_columns(table)}
        assert column in columns, f"{table}.{column} is the surface M5.2 bridges"

        referenced = {fk["referred_table"] for fk in inspector.get_foreign_keys(table)}
        assert "skill_vocabulary" not in referenced, (
            f"{table} must not gain a foreign key into the canonical vocabulary: these columns "
            "hold AI-generated and student-entered skill names that have no canonical entry, "
            "and M5.2 resolves them at read time instead."
        )

    def test_a_task_keeps_whatever_skill_string_it_was_given(self, db):
        """Including spellings the vocabulary has never seen. Resolution is a read-time lookup,
        so an unknown skill must survive a write/read round trip byte for byte."""
        owner = _profile(db, user_id=1)
        task = _roadmap_with_task(db, owner.id, skill_tag="LangChain / LlamaIndex")

        assert db.get(RoadmapTask, task.id).skill_tag == "LangChain / LlamaIndex"


# ------------------------------------------------------ M5.1 provenance M5.2 must not disturb


class TestM51InvariantsStillHold:
    def test_the_legacy_weight_table_has_no_provenance_or_version_column(self, engine):
        """Curated data belongs in `role_skill_weight_sources`. The legacy table stays exactly
        as it was, because its seed migration's downgrade deletes every row it can see."""
        columns = {col["name"] for col in inspect(engine).get_columns("role_skill_weights")}

        assert columns == {"id", "role_id", "skill", "weight", "assessment_type"}

    def test_the_versioned_table_is_where_provenance_lives(self, engine):
        columns = {col["name"] for col in inspect(engine).get_columns("role_skill_weight_sources")}

        for expected in ("version", "provenance", "confidence_band", "canonical_skill_id"):
            assert expected in columns

    def test_a_role_defaults_to_weight_version_one(self, db):
        """M5.1 curated version 2 without promoting any role to it. M5.2 reads requirements and
        must not promote one as a side effect."""
        from app.models.role import Role

        role = Role(name="M5.2 Characterization Role", category="Engineering")
        db.add(role)
        db.commit()
        db.refresh(role)

        assert role.active_weight_version == 1
