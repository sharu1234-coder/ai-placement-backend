"""curate role weights version two

TALVIORA AI M5.1 Phase D. Writes version 2 for the thirteen roles that have existing evidence,
into role_skill_weight_sources only. No role's `active_weight_version` is changed, so this
migration alters no live calculation: every reader still sees version 1 until an owner promotes
a role with a single UPDATE.

No weight here is invented. Two kinds of evidence exist in this product, and version 2 uses
only those:

  (a) The eleven roles that already carry weights. Version 2 is version 1's weights, unchanged
      in value, with skill names normalised to canonical spellings WHERE THAT IS SAFE -- see
      below. Confidence bands are carried forward untouched, because renaming a skill does not
      improve the evidence behind its weight.

  (b) UI/UX Designer and HR Recruiter, which have no weights at all but do have a hand-authored
      ROLE_FAMILIES definition. Their weights come from that definition at the weighting the
      existing model already applies to it -- skill_graph._CORE_SKILL_WEIGHT (1.0) and
      _TOOL_WEIGHT (0.6), both of which are steps on the established seven-point scale. Single
      source, so confidence is `low`.

Only four of the eight non-canonical names are renamed, and that limit is the point.
Evidence is matched by token set (skill_matching.skill_present: `skill_tokens <= resume_tokens
or resume_tokens <= skill_tokens`), so a rename whose tokens are not a superset or subset of
the original silently stops matching evidence a student has already earned:

  RENAMED -- tokens compatible, evidence keeps matching
    Cloud              -> Cloud Platforms        {cloud} is a subset of {cloud, platforms}
    Cloud platforms    -> Cloud Platforms        identical tokens, case only
    Security fundamentals -> Security Fundamentals   identical tokens, case only

  NOT RENAMED -- tokens incompatible, rename would discard earned evidence
    DBMS               -> Databases              {dbms} vs {databases}
    Networks           -> Networking             {networks} vs {networking}
    Security basics    -> Security Fundamentals  {basics, security} vs {fundamentals, security}

These four rows keep the name they were measured under, while `canonical_skill_id` still points
at the canonical skill -- which is exactly the split the schema was built for: the canonical
reference makes curation coherent, the `skill_name` snapshot keeps measurement stable. Renaming
them needs an evidence-key migration, which is a separate, owner-approved piece of work.

Catalog phrases are not skill names, so three classes are deliberately excluded from weights
rather than guessed at:
  * product disjunctions naming interchangeable tools ("FigJam or Miro")
  * indefinite placeholders with no referent ("A prototyping tool", "An HRIS platform")
  * a duplicate of a core skill already weighted higher ("Figma" as a tool, 1.0 as a core skill)
Each exclusion is recorded in the vocabulary notes rather than silently dropped.

New canonical skills follow the conventions the existing 63 rows already use: a named product
is `tool` (as Excel and Power BI are), a scenario/judgment skill is `case_study` (as Case
studies and Test design are), and conceptual knowledge is `technical` (as 29 existing rows are).

Revision ID: f619bf75ab86
Revises: e5082d64fa75
Create Date: 2026-12-27
"""
import datetime
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "f619bf75ab86"
down_revision: Union[str, None] = "e5082d64fa75"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_CURATED_ON = datetime.date(2026, 12, 27)
_CURATED_VERSION = 2

# Renames whose token set is a superset or subset of the original, so skill_present keeps
# matching evidence earned under the old name.
_SAFE_RENAMES = {
    "cloud": "Cloud Platforms",
    "cloud platforms": "Cloud Platforms",
    "security fundamentals": "Security Fundamentals",
}

# Names kept exactly as measured, with the reason recorded on every row that uses them.
_NAME_KEPT_NOTE = {
    "dbms": "Name kept as measured: tokens {dbms} and {databases} do not overlap, so renaming "
    "to the canonical Databases would stop matching evidence already earned under DBMS. "
    "canonical_skill_id still links the two.",
    "networks": "Name kept as measured: tokens {networks} and {networking} do not overlap, so "
    "renaming to the canonical Networking would stop matching evidence already earned under "
    "Networks. canonical_skill_id still links the two.",
    "security basics": "Name kept as measured: tokens {basics, security} and "
    "{fundamentals, security} are neither a subset of the other, so renaming to the canonical "
    "Security Fundamentals would stop matching earned evidence. canonical_skill_id still links "
    "the two.",
}

_NORMALISED_NOTE = (
    "Curated from version 1. Weight unchanged; skill name normalised to its canonical spelling, "
    "which is token-compatible with the measured name so earned evidence still matches."
)
_UNCHANGED_NOTE = "Curated from version 1. Weight and name both unchanged; the name was already canonical."

# Canonical skills the two catalog-only roles need, which the seeded 38 do not contain.
# (key, canonical_name, assessment_type, notes)
_NEW_CANONICAL: tuple[tuple[str, str, str, str | None], ...] = (
    ("user_research", "User Research", "technical", None),
    ("wireframing_prototyping", "Wireframing & Prototyping", "technical",
     "Kept as one skill rather than split: unlike Statistics/Probability, there is no evidence "
     "in this product that the two halves are assessed separately."),
    ("visual_design", "Visual Design", "technical", None),
    ("design_systems", "Design Systems", "technical", None),
    ("usability_testing", "Usability Testing", "technical", None),
    ("figma", "Figma", "tool", None),
    ("communication_storytelling", "Communication & Storytelling", "case_study", None),
    ("recruitment_lifecycle", "Recruitment Lifecycle", "technical", None),
    ("interviewing_techniques", "Interviewing Techniques", "case_study", None),
    ("labor_law_basics", "Labor Law Basics", "technical", None),
    ("hr_analytics", "HR Analytics", "technical", None),
    ("communication", "Communication", "case_study", None),
    ("conflict_resolution", "Conflict Resolution", "case_study", None),
    ("hris_tools", "HRIS Tools", "tool", None),
    ("applicant_tracking_systems", "Applicant Tracking Systems", "tool", None),
    ("linkedin_recruiter", "LinkedIn Recruiter", "tool", None),
)

# Catalog display phrases that resolve onto a canonical skill. (phrase, canonical_key)
_CATALOG_ALIASES: tuple[tuple[str, str], ...] = (
    ("Basic HTML/CSS awareness", "html_css"),
    ("An ATS (Applicant Tracking System)", "applicant_tracking_systems"),
)

# Catalog phrases that name no single skill. Recorded so the decision is auditable instead of
# looking like an oversight. (phrase, reason)
_CATALOG_UNMAPPED: tuple[tuple[str, str], ...] = (
    ("FigJam or Miro", "Product disjunction: names two interchangeable products, not a skill."),
    ("A prototyping tool", "Indefinite placeholder: names a category of tool, with no referent."),
    ("An HRIS platform", "Indefinite placeholder; the capability is already weighted as the core skill HRIS Tools."),
)

# (role_name, [(canonical_key, weight)]). Core skills at 1.0 and tools at 0.6 -- the weighting
# skill_graph already applies to ROLE_FAMILIES, not a new judgement.
_CATALOG_ROLE_WEIGHTS: tuple[tuple[str, tuple[tuple[str, float], ...]], ...] = (
    (
        "UI/UX Designer",
        (
            ("user_research", 1.0),
            ("wireframing_prototyping", 1.0),
            ("visual_design", 1.0),
            ("design_systems", 1.0),
            ("usability_testing", 1.0),
            ("figma", 1.0),
            ("communication_storytelling", 1.0),
            ("html_css", 0.6),
        ),
    ),
    (
        "HR Recruiter",
        (
            ("recruitment_lifecycle", 1.0),
            ("interviewing_techniques", 1.0),
            ("labor_law_basics", 1.0),
            ("hr_analytics", 1.0),
            ("communication", 1.0),
            ("conflict_resolution", 1.0),
            ("hris_tools", 1.0),
            ("applicant_tracking_systems", 0.6),
            ("linkedin_recruiter", 0.6),
            ("excel", 0.6),
        ),
    ),
)

_CATALOG_SOURCE_REF = "app/services/career_path/role_catalog.py ROLE_FAMILIES"
_CATALOG_NOTE = (
    "Curated from the hand-authored ROLE_FAMILIES definition, at the weighting the existing "
    "model already applies to it (core 1.0, tool 0.6 -- skill_graph._CORE_SKILL_WEIGHT / "
    "_TOOL_WEIGHT). Single source, so confidence is low. No prior weights existed for this role."
)


def _fold(value: str) -> str:
    return " ".join(value.split()).casefold()


def upgrade() -> None:
    conn = op.get_bind()
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)

    # --- (a) version 2 for every role that already carries version-1 weights -----------------
    version_one = conn.execute(
        sa.text(
            "SELECT s.role_id, s.canonical_skill_id, s.skill_name, s.assessment_type, s.weight, "
            "       s.confidence_band, v.canonical_name "
            "FROM role_skill_weight_sources s JOIN skill_vocabulary v ON v.id = s.canonical_skill_id "
            "WHERE s.version = 1 ORDER BY s.role_id, s.skill_name"
        )
    ).fetchall()

    curated_rows = []
    for role_id, canonical_skill_id, skill_name, assessment_type, weight, confidence_band, canonical_name in (
        version_one
    ):
        folded = _fold(skill_name)
        if folded in _NAME_KEPT_NOTE:
            curated_name = skill_name
            note = _NAME_KEPT_NOTE[folded]
        elif folded in _SAFE_RENAMES:
            curated_name = _SAFE_RENAMES[folded]
            note = _NORMALISED_NOTE if curated_name != skill_name else _UNCHANGED_NOTE
        else:
            curated_name = skill_name
            note = _UNCHANGED_NOTE

        curated_rows.append(
            {
                "role_id": role_id,
                "canonical_skill_id": canonical_skill_id,
                "skill_name": curated_name,
                "assessment_type": assessment_type,
                # Value never changes: this curation pass is about identity, not re-weighting.
                "weight": weight,
                "version": _CURATED_VERSION,
                "provenance": "curated",
                "source_ref": "role_skill_weight_sources v1; alembic:f619bf75ab86",
                "observed_at": _CURATED_ON,
                "evidence_notes": note,
                # Carried forward: renaming a skill does not improve the evidence behind it.
                "confidence_band": confidence_band,
                "created_at": now,
            }
        )

    # --- new canonical skills and catalog aliases -------------------------------------------
    existing_keys = {row[0] for row in conn.execute(sa.text("SELECT key FROM skill_vocabulary")).fetchall()}
    for key, name, assessment_type, notes in _NEW_CANONICAL:
        if key in existing_keys:
            continue
        conn.execute(
            sa.text(
                "INSERT INTO skill_vocabulary "
                "(key, canonical_name, assessment_type, provenance, status, notes, created_at) "
                "VALUES (:key, :name, :atype, 'curated', 'active', :notes, :created_at)"
            ),
            {"key": key, "name": name, "atype": assessment_type, "notes": notes, "created_at": now},
        )

    key_to_id = {
        row[0]: row[1] for row in conn.execute(sa.text("SELECT key, id FROM skill_vocabulary")).fetchall()
    }
    existing_aliases = {
        row[0] for row in conn.execute(sa.text("SELECT alias_folded FROM skill_aliases")).fetchall()
    }
    alias_rows = []
    for key, name, _atype, _notes in _NEW_CANONICAL:
        if _fold(name) not in existing_aliases:
            alias_rows.append(
                {"cid": key_to_id[key], "alias": name, "folded": _fold(name), "source": "role_catalog"}
            )
            existing_aliases.add(_fold(name))
    for phrase, key in _CATALOG_ALIASES:
        if _fold(phrase) not in existing_aliases:
            alias_rows.append(
                {"cid": key_to_id[key], "alias": phrase, "folded": _fold(phrase), "source": "role_catalog"}
            )
            existing_aliases.add(_fold(phrase))
    if alias_rows:
        conn.execute(
            sa.text(
                "INSERT INTO skill_aliases (canonical_skill_id, alias, alias_folded, source, created_at) "
                "VALUES (:cid, :alias, :folded, :source, :created_at)"
            ),
            [dict(row, created_at=now) for row in alias_rows],
        )

    # --- (b) version 2 for the two catalog-only roles ----------------------------------------
    for role_name, weights in _CATALOG_ROLE_WEIGHTS:
        role_id = conn.execute(
            sa.text("SELECT id FROM roles WHERE name = :name"), {"name": role_name}
        ).scalar()
        if role_id is None:
            continue
        for key, weight in weights:
            canonical = conn.execute(
                sa.text("SELECT id, canonical_name, assessment_type FROM skill_vocabulary WHERE key = :key"),
                {"key": key},
            ).first()
            if canonical is None:
                continue
            curated_rows.append(
                {
                    "role_id": role_id,
                    "canonical_skill_id": canonical[0],
                    "skill_name": canonical[1],
                    "assessment_type": canonical[2],
                    "weight": weight,
                    "version": _CURATED_VERSION,
                    "provenance": "curated",
                    "source_ref": _CATALOG_SOURCE_REF,
                    "observed_at": _CURATED_ON,
                    "evidence_notes": _CATALOG_NOTE,
                    "confidence_band": "low",
                    "created_at": now,
                }
            )

    if curated_rows:
        conn.execute(
            sa.text(
                "INSERT INTO role_skill_weight_sources "
                "(role_id, canonical_skill_id, skill_name, assessment_type, weight, version, provenance, "
                " source_ref, observed_at, evidence_notes, confidence_band, created_at) "
                "VALUES (:role_id, :canonical_skill_id, :skill_name, :assessment_type, :weight, :version, "
                " :provenance, :source_ref, :observed_at, :evidence_notes, :confidence_band, :created_at)"
            ),
            curated_rows,
        )

    # Catalog phrases that map to no skill, recorded rather than dropped silently.
    for phrase, reason in _CATALOG_UNMAPPED:
        conn.execute(
            sa.text(
                "INSERT INTO skill_vocabulary "
                "(key, canonical_name, assessment_type, provenance, status, notes, created_at) "
                "VALUES (:key, :name, 'tool', 'curated', 'deprecated', :notes, :created_at)"
            ),
            {
                "key": f"unmapped_{_fold(phrase).replace(' ', '_').replace('/', '_')}"[:60],
                "name": phrase,
                "notes": f"NOT a weightable skill. {reason} Recorded as deprecated so the decision is "
                "auditable and the phrase is never silently promoted to a requirement.",
                "created_at": now,
            },
        )


def downgrade() -> None:
    conn = op.get_bind()
    # Version 1 is untouched by this migration, so removing version 2 restores the previous
    # state exactly. No role was promoted, so nothing was reading these rows.
    conn.execute(
        sa.text("DELETE FROM role_skill_weight_sources WHERE version = :version"),
        {"version": _CURATED_VERSION},
    )
    conn.execute(sa.text("DELETE FROM skill_aliases WHERE source = 'role_catalog'"))
    # Release any profile-skill annotation pointing at a curated entry before removing it.
    # Nothing in M5.1 populates skills.canonical_skill_id, so this is normally a no-op -- but a
    # rollback must not fail on a foreign key because something later started using the column.
    # The column is nullable precisely so clearing it loses nothing: skills.name is the
    # authoritative free text.
    conn.execute(
        sa.text(
            "UPDATE skills SET canonical_skill_id = NULL WHERE canonical_skill_id IN "
            "(SELECT id FROM skill_vocabulary WHERE provenance = 'curated')"
        )
    )
    conn.execute(sa.text("DELETE FROM skill_vocabulary WHERE provenance = 'curated'"))
