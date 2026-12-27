"""Canonical skill resolution (M5.1 Phase B).

Every function here is **non-destructive**: an unrecognised skill name resolves to itself and
is never rejected, rewritten or dropped. That is not defensive politeness, it is a hard
requirement of the data model:

  * `GeneratedRoleOverview.core_skills` is `List[str]` -- unconstrained model output. An
    AI-assisted Career Path persists those strings verbatim into `CareerPath.role_overview`,
    and `skill_graph.get_role_skill_weights_from_overview` reads them straight back. A skill
    name that must be in the vocabulary to be usable would break that tier outright.
  * `ReadinessSnapshot.per_skill_confidence_percent` is a `{skill_name: percent}` record of a
    measurement taken on a given day. Resolution must never be applied to those keys.

So the vocabulary makes *curation* coherent -- it lets "Networks" and "Networking" be
recognised as one skill when weights are curated -- without constraining what a role may claim
or what a student may hold.
"""

from typing import Dict, Iterable, List, Optional

from sqlalchemy.orm import Session

from app.models.skill_vocabulary import SkillAlias, SkillVocabulary


def fold_skill_name(value: str) -> str:
    """The lookup form of a skill name: whitespace collapsed, case folded.

    Must stay identical to the `_fold` helper in alembic b2d5fa31c742 and c3e60b42d853, which
    populate `skill_aliases.alias_folded`. casefold() rather than lower() so non-ASCII names
    fold the way the Unicode standard says they should.
    """
    return " ".join(value.split()).casefold()


def resolve(db: Session, skill_name: str) -> Optional[SkillVocabulary]:
    """The canonical skill for a name, or None if the vocabulary does not know it.

    None is an ordinary, expected answer -- see the module docstring. Callers that need a
    display name should use `canonical_name_for`, which falls back to the input.
    """
    if not skill_name or not skill_name.strip():
        return None
    return (
        db.query(SkillVocabulary)
        .join(SkillAlias, SkillAlias.canonical_skill_id == SkillVocabulary.id)
        .filter(SkillAlias.alias_folded == fold_skill_name(skill_name))
        .first()
    )


def resolve_many(db: Session, skill_names: Iterable[str]) -> Dict[str, Optional[SkillVocabulary]]:
    """Resolve a batch in one query, keyed by the caller's original strings.

    One query rather than one per skill: a role's weight set is read on every Career Twin open,
    and the N+1 version of this would sit directly behind the canonical evidence-coverage
    figure.
    """
    originals = [name for name in skill_names if name and name.strip()]
    if not originals:
        return {}

    folded_by_original = {name: fold_skill_name(name) for name in originals}
    rows = (
        db.query(SkillAlias.alias_folded, SkillVocabulary)
        .join(SkillVocabulary, SkillVocabulary.id == SkillAlias.canonical_skill_id)
        .filter(SkillAlias.alias_folded.in_(set(folded_by_original.values())))
        .all()
    )
    by_folded = {folded: canonical for folded, canonical in rows}
    return {name: by_folded.get(folded) for name, folded in folded_by_original.items()}


def canonical_name_for(db: Session, skill_name: str) -> str:
    """The canonical spelling of a skill, or the input unchanged when it is unknown.

    The pass-through is the point: an AI-generated skill name no one has curated is still a
    real thing the student is being measured on, and renaming it to nothing would be worse than
    leaving it as written.
    """
    canonical = resolve(db, skill_name)
    return canonical.canonical_name if canonical is not None else skill_name


def aliases_for(db: Session, canonical_skill_id: int) -> List[str]:
    """Every observed spelling that resolves to a canonical skill, for display and audit."""
    rows = (
        db.query(SkillAlias.alias)
        .filter(SkillAlias.canonical_skill_id == canonical_skill_id)
        .order_by(SkillAlias.alias)
        .all()
    )
    return [row[0] for row in rows]
