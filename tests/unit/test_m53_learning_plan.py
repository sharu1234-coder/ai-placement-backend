"""M5.3-C -- the role learning plan.

What these tests protect:

  * The plan is a *composition*, so the properties worth asserting are the joins: a requirement
    is attributed to the resource that actually serves it, including when the alias table
    matched it under a different spelling.
  * Nothing is inflated. Completing every resource attached to a skill must not make that skill
    "satisfied" -- only the evidence engine's own `verified` does that. This is the single most
    important assertion in the file, because it is the failure the evidence ladder exists to
    prevent and it would be invisible to a student until an interview.
  * A role nobody has curated says so, and does not acquire requirements to fill the screen.
  * No sixth percentage is introduced anywhere in the response.
"""

import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database.base import Base
from app.models.assessment_blueprint import AssessmentBlueprint
from app.models.career_path import CareerPath
from app.models.career_path_project import CareerPathProject
from app.models.career_path_skill_item import CareerPathSkillItem
from app.models.learning_progress import (
    PROGRESS_COMPLETED,
    PROGRESS_IN_PROGRESS,
    LearningProgress,
)
from app.models.learning_resource import VERIFICATION_CURATED, LearningResource
from app.models.role import Role
from app.models.role_skill_weight_source import RoleSkillWeightSource
from app.models.skill_vocabulary import SkillAlias, SkillVocabulary
from app.services import learning_plan, learning_resources

PROFILE_ID = 1


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def _role(db, name="Backend Developer", requirements=()):
    """A role with curated version-2 requirements, plus the vocabulary each one needs."""
    role = Role(name=name, category="Engineering", status="active", active_weight_version=2)
    db.add(role)
    db.commit()
    db.refresh(role)
    for skill, weight, assessment in requirements:
        canonical = SkillVocabulary(
            key=skill.casefold().replace(" ", "_"),
            canonical_name=skill,
            assessment_type=assessment,
            provenance="curated",
            status="active",
        )
        db.add(canonical)
        db.commit()
        db.refresh(canonical)
        # Resolution is alias-table driven: a canonical row on its own resolves nothing.
        db.add(SkillAlias(canonical_skill_id=canonical.id, alias=skill, alias_folded=skill.casefold()))
        db.add(
            RoleSkillWeightSource(
                role_id=role.id,
                canonical_skill_id=canonical.id,
                skill_name=skill,
                weight=weight,
                assessment_type=assessment,
                version=2,
                provenance="curated",
                confidence_band="medium",
                observed_at=datetime.date(2026, 12, 1),
            )
        )
    db.commit()
    return role


def _resource(db, skill_name, **overrides) -> LearningResource:
    defaults = dict(
        canonical_skill_id=None,
        skill_name=skill_name,
        skill_name_folded=skill_name.casefold(),
        title=f"{skill_name} guide",
        provider="Python",
        url=f"https://docs.python.org/3/{skill_name.casefold().replace(' ', '-')}/",
        url_host="docs.python.org",
        resource_type="official_tutorial",
        difficulty="beginner",
        language="en",
        estimated_minutes=None,
        pricing="free",
        description=None,
        verification_status=VERIFICATION_CURATED,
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


def _complete(db, resource_id):
    db.add(
        LearningProgress(
            profile_id=PROFILE_ID,
            resource_id=resource_id,
            state=PROGRESS_COMPLETED,
            # The table's own check constraint: COMPLETED implies a timestamp.
            completed_at=datetime.datetime(2026, 12, 20, tzinfo=datetime.timezone.utc),
        )
    )
    db.commit()


def _force_evidence(monkeypatch, states):
    """Stand in for the evidence engine, which has its own extensive tests.

    `states` maps skill name -> state. Patching here keeps these tests about the *composition*
    rather than about re-deriving six evidence sources; the real engine is exercised by
    tests/unit covering evidence_engine itself.
    """
    from app.services.evidence_engine import SkillEvidenceView

    bands = {"claimed": "none", "supported": "low", "stale": "low", "strong": "high", "verified": "very_high"}

    def fake(db, profile_id, skills):
        out = []
        for skill in skills:
            state = states.get(skill, "claimed")
            out.append(
                SkillEvidenceView(
                    skill=skill,
                    state=state,
                    confidence=0.5,
                    confidence_band=bands[state],
                    items=[],
                )
            )
        return out

    monkeypatch.setattr(learning_plan.evidence_engine, "get_all_skill_evidence", fake)


# ------------------------------------------------------------------ the banding rule itself


class TestPriorityBanding:
    """The documented decision table in `_priority_for`, asserted cell by cell."""

    @pytest.mark.parametrize(
        "weight,state,expected",
        [
            # Heavy requirements: a gap of any size is the thing to do now.
            (0.9, "claimed", learning_plan.PRIORITY_FOCUS_NOW),
            (0.9, "supported", learning_plan.PRIORITY_FOCUS_NOW),
            (0.9, "stale", learning_plan.PRIORITY_FOCUS_NOW),
            (0.9, "strong", learning_plan.PRIORITY_MAINTAIN),
            (0.9, "verified", learning_plan.PRIORITY_SATISFIED),
            # Mid weights.
            (0.7, "claimed", learning_plan.PRIORITY_BUILD_NEXT),
            (0.7, "supported", learning_plan.PRIORITY_BUILD_NEXT),
            (0.7, "verified", learning_plan.PRIORITY_SATISFIED),
            # Light weights: no evidence at all still earns a place on the board.
            (0.4, "claimed", learning_plan.PRIORITY_BUILD_NEXT),
            (0.4, "supported", learning_plan.PRIORITY_MAINTAIN),
            (0.4, "verified", learning_plan.PRIORITY_SATISFIED),
        ],
    )
    def test_the_table_holds(self, weight, state, expected):
        assert learning_plan._priority_for(weight, state) == expected

    def test_proven_is_satisfied_at_every_weight(self):
        for weight in (0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0):
            assert learning_plan._priority_for(weight, "verified") == learning_plan.PRIORITY_SATISFIED

    def test_an_unrecognised_state_is_treated_as_unproven_not_as_proven(self):
        """A state this module has never heard of must fail toward 'needs work'. Failing the
        other way would silently mark a skill satisfied on the strength of a typo."""
        assert learning_plan._priority_for(0.9, "banana") == learning_plan.PRIORITY_FOCUS_NOW


# ------------------------------------------------------------------------- the composition


class TestPlanComposition:
    def test_requirements_are_ordered_by_band_then_weight(self, db, monkeypatch):
        role = _role(
            db,
            requirements=[("APIs", 0.9, "technical"), ("SQL", 0.7, "sql"), ("OOP", 0.8, "technical")],
        )
        _force_evidence(monkeypatch, {"APIs": "verified", "SQL": "claimed", "OOP": "claimed"})
        for skill in ("APIs", "SQL", "OOP"):
            _resource(db, skill)

        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)

        # OOP (0.8, claimed) is focus_now; SQL (0.7, claimed) is build_next; APIs is satisfied.
        assert [r.skill_name for r in plan.requirements] == ["OOP", "SQL", "APIs"]
        assert [r.priority for r in plan.requirements] == [
            learning_plan.PRIORITY_FOCUS_NOW,
            learning_plan.PRIORITY_BUILD_NEXT,
            learning_plan.PRIORITY_SATISFIED,
        ]

    def test_the_order_is_identical_across_repeated_calls(self, db, monkeypatch):
        role = _role(db, requirements=[("APIs", 0.8, "technical"), ("OOP", 0.8, "technical")])
        _force_evidence(monkeypatch, {})
        first = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)
        second = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)
        assert [r.skill_name for r in first.requirements] == [r.skill_name for r in second.requirements]

    def test_counts_tally_with_the_requirements(self, db, monkeypatch):
        role = _role(db, requirements=[("APIs", 0.9, "technical"), ("SQL", 0.7, "sql")])
        _force_evidence(monkeypatch, {"APIs": "verified"})
        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)
        assert sum(plan.counts.values()) == len(plan.requirements)
        assert plan.counts[learning_plan.PRIORITY_SATISFIED] == 1
        assert plan.counts[learning_plan.PRIORITY_BUILD_NEXT] == 1

    def test_every_requirement_carries_a_checkable_reason(self, db, monkeypatch):
        role = _role(db, requirements=[("APIs", 0.9, "technical")])
        _force_evidence(monkeypatch, {"APIs": "supported"})
        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)
        reasons = plan.requirements[0].reasons
        assert any("0.9" in reason for reason in reasons), reasons
        assert any("supported" in reason for reason in reasons), reasons

    def test_a_requirement_with_no_resource_says_so_rather_than_being_dropped(self, db, monkeypatch):
        role = _role(db, requirements=[("APIs", 0.9, "technical"), ("Aptitude", 0.4, "aptitude")])
        _force_evidence(monkeypatch, {})
        _resource(db, "APIs")

        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)

        assert [r.skill_name for r in plan.requirements] == ["APIs", "Aptitude"]
        aptitude = [r for r in plan.requirements if r.skill_name == "Aptitude"][0]
        assert aptitude.has_resources is False
        assert "Aptitude" in plan.unresourced_skills
        assert any("No verified resource" in reason for reason in aptitude.reasons)

    def test_the_objective_comes_from_the_stored_assessment_type(self, db, monkeypatch):
        role = _role(db, requirements=[("Aptitude", 0.4, "aptitude")])
        _force_evidence(monkeypatch, {})
        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)
        assert plan.requirements[0].objective == "Clear a timed Aptitude screening round."

    def test_an_unknown_assessment_type_still_gets_an_objective(self, db, monkeypatch):
        role = _role(db, requirements=[("Telepathy", 0.9, "technical")])
        _force_evidence(monkeypatch, {})
        # Rewrite the stored type to something the template table has never seen.
        db.query(RoleSkillWeightSource).update({RoleSkillWeightSource.assessment_type: "mystery"})
        db.commit()
        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)
        assert plan.requirements[0].objective == "Build demonstrable proficiency in Telepathy."


# -------------------------------------------------------- the join the alias table demands


class TestAliasMatchedResourcesAreAttributedCorrectly:
    def test_a_resource_curated_under_another_spelling_counts_for_its_requirement(self, db, monkeypatch):
        """B4's real case: the role requires "Databases"; the catalogue holds "PostgreSQL".

        `_query_for_skills` matches it through `canonical_skill_id`, so the match is correct --
        but its `resource.skill_name` is "PostgreSQL", not "Databases". A plan that grouped on
        the resource's own spelling would report the requirement as having no resource while
        `unresourced_skills` correctly left it out: the two halves of the same response
        disagreeing with each other.
        """
        role = _role(db, requirements=[("Databases", 0.8, "technical")])
        _force_evidence(monkeypatch, {})
        canonical = db.query(SkillVocabulary).filter(SkillVocabulary.canonical_name == "Databases").one()
        _resource(
            db,
            "PostgreSQL",
            canonical_skill_id=canonical.id,
            url="https://www.postgresql.org/docs/",
            url_host="www.postgresql.org",
            provider="PostgreSQL",
        )

        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)

        requirement = plan.requirements[0]
        assert requirement.skill_name == "Databases"
        assert plan.unresourced_skills == ()
        assert requirement.has_resources is True, "alias-matched resource was lost in grouping"
        assert requirement.resources[0].resource.skill_name == "PostgreSQL"

    def test_the_match_records_which_requirement_pulled_it_in(self, db):
        role = _role(db, requirements=[("Databases", 0.8, "technical")])
        canonical = db.query(SkillVocabulary).filter(SkillVocabulary.canonical_name == "Databases").one()
        _resource(
            db,
            "PostgreSQL",
            canonical_skill_id=canonical.id,
            url="https://www.postgresql.org/docs/",
            url_host="www.postgresql.org",
            provider="PostgreSQL",
        )

        matches, _ = learning_resources.resources_for_role(db, role.id)

        assert matches[0].requirement_skill == "Databases"
        assert matches[0].resource.skill_name == "PostgreSQL"


# ------------------------------------------------------------------- nothing is inflated


class TestNothingIsInflated:
    def test_completing_every_resource_does_not_satisfy_the_requirement(self, db, monkeypatch):
        """The assertion this file exists for.

        Finishing a tutorial is not evidence of the skill. If completion could promote a
        requirement to `satisfied`, a student could clear a role's whole plan without ever
        demonstrating anything -- and would find out in an interview.
        """
        role = _role(db, requirements=[("APIs", 0.9, "technical")])
        _force_evidence(monkeypatch, {"APIs": "claimed"})
        resource = _resource(db, "APIs")
        _complete(db, resource.id)

        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)

        assert plan.requirements[0].priority == learning_plan.PRIORITY_FOCUS_NOW
        assert plan.requirements[0].evidence_state == "claimed"
        assert plan.counts[learning_plan.PRIORITY_SATISFIED] == 0

    def test_satisfied_comes_only_from_the_evidence_engine(self, db, monkeypatch):
        role = _role(db, requirements=[("APIs", 0.9, "technical")])
        _force_evidence(monkeypatch, {"APIs": "verified"})
        _resource(db, "APIs")
        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)
        assert plan.requirements[0].priority == learning_plan.PRIORITY_SATISFIED

    def test_opening_a_resource_leaves_the_requirement_where_it_was(self, db, monkeypatch):
        role = _role(db, requirements=[("APIs", 0.9, "technical")])
        _force_evidence(monkeypatch, {"APIs": "claimed"})
        resource = _resource(db, "APIs")
        db.add(LearningProgress(profile_id=PROFILE_ID, resource_id=resource.id, state=PROGRESS_IN_PROGRESS))
        db.commit()

        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)

        assert plan.requirements[0].priority == learning_plan.PRIORITY_FOCUS_NOW


# ----------------------------------------------------------------------- the next action


class TestNextAction:
    def test_it_names_the_top_gap_and_an_unfinished_resource(self, db, monkeypatch):
        role = _role(db, requirements=[("APIs", 0.9, "technical"), ("SQL", 0.5, "sql")])
        _force_evidence(monkeypatch, {})
        _resource(db, "APIs")
        _resource(db, "SQL")

        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)

        assert plan.next_action.kind == learning_plan.NEXT_ACTION_LEARN
        assert plan.next_action.skill_name == "APIs"
        assert plan.next_action.resource_id is not None

    def test_it_turns_to_proving_once_the_material_is_done(self, db, monkeypatch):
        """No resource left to consume is not the same as nothing left to do: the remaining
        work is producing evidence, and the plan has to say which."""
        role = _role(db, requirements=[("APIs", 0.9, "technical")])
        _force_evidence(monkeypatch, {"APIs": "supported"})
        resource = _resource(db, "APIs")
        _complete(db, resource.id)

        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)

        assert plan.next_action.kind == learning_plan.NEXT_ACTION_PROVE
        assert plan.next_action.skill_name == "APIs"
        assert plan.next_action.resource_id is None
        assert "APIs" in plan.next_action.reason

    def test_a_requirement_with_no_resource_asks_the_student_to_prove_it(self, db, monkeypatch):
        role = _role(db, requirements=[("Aptitude", 0.9, "aptitude")])
        _force_evidence(monkeypatch, {})
        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)
        assert plan.next_action.kind == learning_plan.NEXT_ACTION_PROVE

    def test_nothing_is_recommended_when_every_requirement_is_proven(self, db, monkeypatch):
        role = _role(db, requirements=[("APIs", 0.9, "technical")])
        _force_evidence(monkeypatch, {"APIs": "verified"})
        _resource(db, "APIs")
        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)
        assert plan.next_action.kind == learning_plan.NEXT_ACTION_NONE


# ------------------------------------------------------- the honest answer for a bare role


class TestAnUncuratedRoleIsHonest:
    def test_it_reports_insufficient_data_with_a_reason(self, db):
        role = _role(db, name="Mechanical Design Engineer", requirements=[])
        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)

        assert plan.insufficient_data is True
        assert plan.requirements == ()
        assert plan.insufficient_data_reason is not None
        assert "Mechanical Design Engineer" in plan.insufficient_data_reason

    def test_it_invents_no_requirements_to_fill_the_screen(self, db):
        role = _role(db, name="Mechanical Design Engineer", requirements=[])
        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)
        assert sum(plan.counts.values()) == 0
        assert plan.next_action.kind == learning_plan.NEXT_ACTION_NONE
        assert plan.unresourced_skills == ()


# ------------------------------------------------------------ the parameter that was dead


class TestGapSkillsAreFinallyWired:
    def test_the_plan_tells_the_resource_layer_which_skills_are_gaps(self, db, monkeypatch):
        """`resources_for_role(gap_skills=...)` has existed since M5.2 and biases ordering
        toward beginner material, but no production caller ever passed it -- only a test did.
        The plan is its first real caller, and this asserts the argument actually arrives."""
        role = _role(db, requirements=[("APIs", 0.9, "technical")])
        _force_evidence(monkeypatch, {"APIs": "claimed"})
        _resource(db, "APIs")

        seen = {}
        real = learning_resources.resources_for_role

        def spy(db_, role_id, *, per_skill=2, gap_skills=None):
            seen["gap_skills"] = list(gap_skills or [])
            return real(db_, role_id, per_skill=per_skill, gap_skills=gap_skills)

        monkeypatch.setattr(learning_plan.learning_resources, "resources_for_role", spy)
        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)

        assert seen["gap_skills"] == ["APIs"]
        assert plan.requirements[0].resources[0].basis == learning_resources.BASIS_SKILL_GAP

    def test_a_proven_skill_is_not_reported_as_a_gap(self, db, monkeypatch):
        role = _role(db, requirements=[("APIs", 0.9, "technical")])
        _force_evidence(monkeypatch, {"APIs": "verified"})
        _resource(db, "APIs")

        seen = {}
        real = learning_resources.resources_for_role

        def spy(db_, role_id, *, per_skill=2, gap_skills=None):
            seen["gap_skills"] = list(gap_skills or [])
            return real(db_, role_id, per_skill=per_skill, gap_skills=gap_skills)

        monkeypatch.setattr(learning_plan.learning_resources, "resources_for_role", spy)
        learning_plan.build_role_learning_plan(db, PROFILE_ID, role)

        assert seen["gap_skills"] == []


# ------------------------------------------------------------------- no sixth percentage


class TestNoNewScoreIsIntroduced:
    def test_the_response_schema_exposes_no_percentage(self):
        """The product already carries five distinct meters. A sixth, computed from a different
        input set, reads to a student as the others being wrong."""
        from app.schemas.learning import PlanRequirementRead, RoleLearningPlanRead

        banned = ("percent", "percentage", "score", "readiness", "completion_rate")
        for model in (RoleLearningPlanRead, PlanRequirementRead):
            for field in model.model_fields:
                assert not any(word in field.lower() for word in banned), f"{model.__name__}.{field}"

    def test_the_plan_reports_bands_and_counts_only(self, db, monkeypatch):
        role = _role(db, requirements=[("APIs", 0.9, "technical")])
        _force_evidence(monkeypatch, {})
        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)
        assert set(plan.counts) == set(learning_plan.PRIORITY_ORDER)
        assert all(isinstance(value, int) for value in plan.counts.values())


# ------------------------------------------------- applying and proving, not only reading
#
# A plan that offers only reading material is half a plan. `CareerPathProject.skills_demonstrated`
# and `CareerPathSkillItem.practice_blueprint_id` were always the link between a skill and a way
# to apply or prove it; the plan simply had no reference to them. These tests pin that the plan
# reads the student's *own* rows, matches them the way the rest of the app matches skills, and
# invents nothing when there is nothing of theirs to show.


def _career_path(db, profile_id=PROFILE_ID, primary=True) -> CareerPath:
    path = CareerPath(
        profile_id=profile_id,
        role_family_key="sde",
        display_role_name="Software Engineer",
        is_primary=primary,
        generated_via="catalog",
        role_overview={"core_skills": [], "tools": []},
    )
    db.add(path)
    db.commit()
    db.refresh(path)
    return path


def _project(db, path_id, skills, *, title="Build a thing", status="not_started", order_index=0):
    project = CareerPathProject(
        career_path_id=path_id,
        project_key=title.casefold().replace(" ", "_"),
        title=title,
        difficulty="intermediate",
        skills_demonstrated=list(skills),
        technologies=[],
        interview_questions=[],
        order_index=order_index,
        status=status,
    )
    db.add(project)
    db.commit()
    db.refresh(project)
    return project


def _practice_item(db, path_id, skill_key, blueprint_id, order_index=0):
    item = CareerPathSkillItem(
        career_path_id=path_id,
        phase_key="foundations",
        skill_key=skill_key,
        title=f"Learn {skill_key}",
        level="beginner",
        order_index=order_index,
        practice_blueprint_id=blueprint_id,
        status="not_started",
    )
    db.add(item)
    db.commit()
    return item


def _blueprint(db, profile_id=PROFILE_ID) -> AssessmentBlueprint:
    blueprint = AssessmentBlueprint(profile_id=profile_id, source="career_path", sections=[])
    db.add(blueprint)
    db.commit()
    db.refresh(blueprint)
    return blueprint


class TestProjectsAndAssessmentsAreWiredIn:
    def test_a_project_demonstrating_a_requirement_is_attached_to_it(self, db):
        role = _role(db, requirements=[("SQL", 0.9, "sql")])
        path = _career_path(db)
        project = _project(db, path.id, ["SQL"], title="Query a real schema")

        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)

        requirement = plan.requirements[0]
        assert [p.id for p in requirement.projects] == [project.id]
        assert requirement.projects[0].title == "Query a real schema"

    def test_a_project_for_a_different_skill_is_not_attached(self, db):
        role = _role(db, requirements=[("SQL", 0.9, "sql")])
        path = _career_path(db)
        _project(db, path.id, ["Kotlin"], title="Ship an app")

        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)

        assert plan.requirements[0].projects == ()

    def test_projects_match_on_a_folded_skill_name(self, db):
        """A Career Path written by a model spells skills however it likes. The fold is the one
        the alias table is built with, so this cannot drift from the rest of the app."""
        role = _role(db, requirements=[("SQL", 0.9, "sql")])
        path = _career_path(db)
        _project(db, path.id, ["  sql  "])

        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)

        assert len(plan.requirements[0].projects) == 1

    def test_a_requirement_carries_the_practice_assessment_its_skill_item_has(self, db):
        role = _role(db, requirements=[("SQL", 0.9, "sql")])
        path = _career_path(db)
        blueprint = _blueprint(db)
        _practice_item(db, path.id, "SQL", blueprint.id)

        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)

        assert plan.requirements[0].practice_blueprint_id == blueprint.id

    def test_a_student_with_no_career_path_gets_no_projects_and_no_assessment(self, db):
        """The honest empty. These are the student's own rows; there is genuinely nothing to
        show until they have generated a path, and a generic list would be a fabrication."""
        role = _role(db, requirements=[("SQL", 0.9, "sql")])

        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)

        assert plan.requirements[0].projects == ()
        assert plan.requirements[0].practice_blueprint_id is None

    def test_another_students_career_path_is_never_read(self, db):
        role = _role(db, requirements=[("SQL", 0.9, "sql")])
        other_path = _career_path(db, profile_id=PROFILE_ID + 1)
        _project(db, other_path.id, ["SQL"])

        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)

        assert plan.requirements[0].projects == ()

    def test_only_the_primary_career_path_is_read(self, db):
        role = _role(db, requirements=[("SQL", 0.9, "sql")])
        secondary = _career_path(db, primary=False)
        _project(db, secondary.id, ["SQL"])

        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)

        assert plan.requirements[0].projects == ()


class TestProvingIsActionable:
    def test_a_prove_action_carries_the_blueprint_when_one_exists(self, db, monkeypatch):
        """Without it, "prove this next" is advice to go and find a way to. With it, it is a
        button."""
        role = _role(db, requirements=[("SQL", 0.9, "sql")])
        path = _career_path(db)
        blueprint = _blueprint(db)
        _practice_item(db, path.id, "SQL", blueprint.id)
        _force_evidence(monkeypatch, {"SQL": "supported"})

        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)

        assert plan.next_action.kind == learning_plan.NEXT_ACTION_PROVE
        assert plan.next_action.blueprint_id == blueprint.id

    def test_a_prove_action_with_no_blueprint_says_so_by_omission(self, db, monkeypatch):
        role = _role(db, requirements=[("SQL", 0.9, "sql")])
        _force_evidence(monkeypatch, {"SQL": "supported"})

        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)

        assert plan.next_action.kind == learning_plan.NEXT_ACTION_PROVE
        assert plan.next_action.blueprint_id is None

    def test_a_completed_project_is_evidence_but_not_proof(self, db):
        """The rule the evidence ladder exists to protect, restated for the new fields.

        A completed Career Path project is real evidence and the engine already counts it --
        `evidence_engine` reads exactly these rows, so the plan's `projects` list and the
        requirement's `evidence_state` are two views of one fact rather than two systems that
        could disagree. What it is not is *proof*: one self-asserted source reaches `supported`,
        never `verified`, so the requirement stays in a gap band and the student is not told
        they have demonstrated something they have only claimed.
        """
        role = _role(db, requirements=[("SQL", 0.9, "sql")])
        path = _career_path(db)
        _project(db, path.id, ["SQL"], status="completed")

        plan = learning_plan.build_role_learning_plan(db, PROFILE_ID, role)

        requirement = plan.requirements[0]
        assert requirement.evidence_state == "supported"
        assert requirement.evidence_state != "verified"
        assert requirement.priority == learning_plan.PRIORITY_FOCUS_NOW
        assert requirement.priority != learning_plan.PRIORITY_SATISFIED
