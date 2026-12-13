"""TALVIORA AI M3 Phase 5: AI-worded insight notes for ATS Intelligence recommendations must
be grounded in deterministic resume facts and must never contradict the deterministic
match_state they are attached to.

Mirrors tests/unit/test_resume_recommendation_grounding.py's own doctrine: every test here
drives the real validator with structured output a hostile or hallucinating model could
genuinely return -- not with prompt text -- because the whole point of the fix is that it
holds regardless of what the model says.
"""

from app.ai.schemas.ats_intelligence_insight import GeneratedAtsInsight
from app.services import jd_grounding
from app.services.jd_grounding import GroundedRecommendation, ResumeFacts, ResumeProject


def _facts() -> ResumeFacts:
    """A student who genuinely knows Python and built one named project, and nothing else."""
    return ResumeFacts(
        has_resume=True,
        skills=["Python", "Pandas"],
        projects=[
            ResumeProject(
                title="Bus Tracker",
                description="Live bus arrival board for the campus shuttle",
                tech_stack="Python, Flask",
                source="resume",
            )
        ],
        weak_sections=["summary"],
        experience_count=0,
        project_count=1,
        certification_count=0,
    )


def _recommendations() -> list:
    return [
        GroundedRecommendation(
            id="req-1",
            requirement_value="SQL",
            category="skill",
            importance="required",
            match_state="NOT_FOUND",
            resume_evidence=[],
        ),
        GroundedRecommendation(
            id="req-2",
            requirement_value="Kubernetes",
            category="tool",
            importance="preferred",
            match_state="NEEDS_REVIEW",
            resume_evidence=["Deployed microservices on Kubernetes clusters"],
        ),
    ]


def _insight(**overrides) -> GeneratedAtsInsight:
    base = dict(id="req-1", insight="Your Bus Tracker project shows Python, which is a good base to build on.")
    base.update(overrides)
    return GeneratedAtsInsight(**base)


def _ground(items) -> dict:
    return jd_grounding.ground_recommendation_insights(_facts(), _recommendations(), items)


class TestGroundedInsightsSurvive:
    def test_an_insight_pointing_to_a_real_project_is_kept(self):
        kept = _ground([_insight()])
        assert kept == {"req-1": "Your Bus Tracker project shows Python, which is a good base to build on."}

    def test_an_insight_pointing_to_a_real_skill_is_kept(self):
        kept = _ground([_insight(insight="You already list Python as a skill, which is a transferable base.")])
        assert "req-1" in kept

    def test_an_insight_pointing_to_a_flagged_weak_section_is_kept(self):
        kept = _ground([_insight(insight="Your summary section is flagged as thin and could tie this in.")])
        assert "req-1" in kept

    def test_an_insight_for_a_needs_review_recommendation_is_kept(self):
        kept = _ground(
            [_insight(id="req-2", insight="Your Bus Tracker project description already names this Kubernetes work.")]
        )
        assert "req-2" in kept

    def test_multiple_ids_can_each_keep_their_own_insight(self):
        kept = _ground(
            [
                _insight(id="req-1", insight="Your Bus Tracker project uses Python already."),
                _insight(id="req-2", insight="Your Bus Tracker project description names this Kubernetes work."),
            ]
        )
        assert set(kept) == {"req-1", "req-2"}

    def test_a_small_ordinal_is_not_treated_as_an_invented_metric(self):
        kept = _ground([_insight(insight="Your Bus Tracker project has 2 bullet points worth expanding.")])
        assert "req-1" in kept


class TestFabricatedInsightsAreDropped:
    def test_an_id_this_call_never_asked_about_is_dropped(self):
        kept = _ground([_insight(id="req-999")])
        assert kept == {}

    def test_an_empty_insight_is_dropped(self):
        kept = _ground([_insight(insight="   ")])
        assert kept == {}

    def test_an_insight_citing_nothing_we_know_is_dropped(self):
        kept = _ground([_insight(insight="This is a solid, well-presented resume overall.")])
        assert kept == {}

    def test_an_invented_metric_is_dropped(self):
        kept = _ground([_insight(insight="Your Bus Tracker project reduced load times by 40%.")])
        assert kept == {}

    def test_a_possession_claim_on_a_not_found_requirement_is_dropped(self):
        """The highest-stakes case: the matcher found no evidence of SQL at all, and the
        model asserts the candidate already has it. Grounded in a real fact (Bus Tracker) so
        this trips the possession-claim guard specifically, not the separate grounding check
        below -- a possession claim with no grounded fact at all would be dropped by the
        grounding check regardless of this guard's presence, which would not prove it works."""
        kept = _ground(
            [_insight(id="req-1", insight="You already have strong SQL experience from your Bus Tracker project.")]
        )
        assert kept == {}

    def test_a_possession_claim_on_a_needs_review_requirement_is_also_dropped(self):
        """NEEDS_REVIEW already has real evidence, but the insight is still additive prose,
        not the authoritative explanation -- the blunt guard applies to every non-MATCHED
        state alike, not only NOT_FOUND. Grounded in Python so the grounding check alone
        would otherwise have kept this, isolating the possession-claim guard."""
        kept = _ground(
            [_insight(id="req-2", insight="You already demonstrate Kubernetes as well as you demonstrate Python.")]
        )
        assert kept == {}

    def test_demonstrate_possession_claim_is_dropped_case_insensitively(self):
        kept = _ground(
            [_insight(id="req-1", insight="You CURRENTLY DEMONSTRATE SQL across your Bus Tracker project.")]
        )
        assert kept == {}


class TestMixedOutput:
    def test_only_the_grounded_insights_survive(self):
        items = [
            _insight(id="req-1", insight="Your Bus Tracker project uses Python already."),
            _insight(id="req-1", insight="You already have strong SQL experience from your Bus Tracker project."),
            _insight(id="req-2", insight="Your Bus Tracker project description names this Kubernetes work."),
            _insight(id="req-999", insight="Your Bus Tracker project uses Python already."),
        ]
        kept = _ground(items)
        # The second req-1 entry would overwrite the first survivor in the dict -- but since
        # it is itself dropped by the possession-claim guard, req-1's kept value stays the
        # first entry.
        assert kept == {
            "req-1": "Your Bus Tracker project uses Python already.",
            "req-2": "Your Bus Tracker project description names this Kubernetes work.",
        }

    def test_an_empty_generation_grounds_to_nothing_without_error(self):
        assert _ground([]) == {}


class TestNoResumeStillRefusesToInvent:
    def test_a_student_with_no_projects_or_skills_grounds_nothing(self):
        bare = ResumeFacts(has_resume=True, skills=[], projects=[], weak_sections=[])
        kept = jd_grounding.ground_recommendation_insights(
            bare, _recommendations(), [_insight(insight="Your Python skills transfer well here.")]
        )
        assert kept == {}
