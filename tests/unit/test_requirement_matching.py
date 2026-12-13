from app.services.requirement_matching import evaluate_requirement


def _evaluate(value, resume_skills=(), evidence_texts=(), importance="required", category="skill"):
    return evaluate_requirement(
        requirement_id=1,
        category=category,
        value=value,
        is_explicit=True,
        importance=importance,
        resume_skills=resume_skills,
        evidence_texts=evidence_texts,
    )


def test_matched_when_skill_listed_directly():
    result = _evaluate("Docker", resume_skills=["Docker", "Python"])
    assert result.match_state == "MATCHED"
    assert result.resume_evidence == ["Docker"]


def test_matched_is_token_boundary_not_substring():
    # Regression guard: "R" must never match inside "Docker".
    result = _evaluate("R", resume_skills=["Docker", "Python"])
    assert result.match_state != "MATCHED"


def test_matched_handles_subset_tokens_either_direction():
    assert _evaluate("React", resume_skills=["react.js"]).match_state == "MATCHED"
    assert _evaluate("React.js", resume_skills=["react"]).match_state == "MATCHED"


def test_needs_review_when_only_in_project_text_not_skills():
    result = _evaluate(
        "Kubernetes",
        resume_skills=["Python", "Docker"],
        evidence_texts=["Deployed microservices on Kubernetes clusters for a course project."],
    )
    assert result.match_state == "NEEDS_REVIEW"
    assert len(result.resume_evidence) == 1


def test_partial_when_only_overlapping_tokens_in_evidence():
    result = _evaluate(
        "AWS Lambda",
        resume_skills=["Python"],
        evidence_texts=["Deployed a Python application on AWS EC2."],
    )
    assert result.match_state == "PARTIAL"


def test_not_found_when_no_evidence_anywhere():
    result = _evaluate(
        "Kubernetes",
        resume_skills=["Python", "Docker"],
        evidence_texts=["Built a REST API with Flask."],
    )
    assert result.match_state == "NOT_FOUND"
    assert result.resume_evidence == []
    assert "does not necessarily mean" in result.explanation


def test_not_found_explanation_never_asserts_absence_as_fact():
    result = _evaluate("Kubernetes")
    assert "does not necessarily mean you lack" in result.explanation


def test_preserves_requirement_metadata_on_every_state():
    result = _evaluate("Kubernetes", category="tool", importance="preferred")
    assert result.category == "tool"
    assert result.importance == "preferred"
    assert result.is_explicit is True


def test_empty_requirement_value_never_matches():
    result = _evaluate("", resume_skills=["python"])
    assert result.match_state == "NOT_FOUND"
