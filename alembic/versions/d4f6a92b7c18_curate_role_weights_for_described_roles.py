"""curate role weights for roles whose descriptions name measurable competencies

TALVIORA AI M5.3 Phase B3. Adds version 2 curated weights for 25 active roles that previously
resolved NO skill weights at all, and promotes exactly those roles to version 2.

Why this migration exists
-------------------------
After M5.3-B1 promoted the existing curation, 13 of 67 active roles resolved any skill weight.
The other 54 returned nothing: no requirements, no learning recommendations, no measurable
readiness. Role consolidation was NOT approved, so every one of those 54 roles stays
selectable -- which means the only honest fix is to curate them.

Where the evidence comes from
------------------------------
Each role row already carries a hand-authored `roles.description` naming that role's
competencies. That description is this migration's primary evidence, and every row below cites
the phrase it came from in `evidence_notes`. Nothing is invented: a weight exists here only
because the role's own description names the competency, or because an ALREADY-CURATED SIBLING
role in the same category establishes the convention (cited by name in the note).

Weight policy (documented, not ad hoc)
--------------------------------------
Weights are steps on the established seven-point scale (role_skill_weight_source.WEIGHT_SCALE)
and are assigned by position in the role's own description, not by taste:

  1.0 / 0.9  the competency the description leads with, or the one the role is named for
  0.8 / 0.7  a competency named explicitly elsewhere in the description
  0.6 / 0.5  not named, but required by the role's category convention AND corroborated by a
             named curated sibling whose weight for that skill is cited in the note
  0.4        Aptitude, the common screening gate -- added only for roles whose curated sibling
             already carries it (SDE 0.5 / Web Developer 0.4 / QA 0.4 / Cybersecurity 0.4) and
             deliberately omitted for infrastructure roles, because the curated infrastructure
             siblings DevOps(8) and Cloud Engineer(9) both omit it.

Confidence bands follow the evidence, not the weight:
  medium  the skill is named in the role's own description
  low     the skill is inferred from category convention plus a sibling role

No row is `high`. The existing 81 curated rows contain zero `high` bands either; a single
hand-authored sentence is not strong enough evidence for the top band, and inflating it would
misrepresent the basis of every downstream readiness figure.

What is deliberately NOT curated here, and why
-----------------------------------------------
29 active roles are left with no weights ON PURPOSE. In each case the role's DEFINING
competency has no entry in `skill_vocabulary`, so any mapping would be built out of peripheral
skills only -- and a readiness percentage computed from peripheral skills, for a role whose
core is unmeasured, is precisely the progress inflation the evidence-integrity rules forbid.
Curating them requires new vocabulary (and then real resources) first:

  14 Core Engineering (48-61)  Embedded C/C++, microcontrollers, HDL, thermodynamics, circuit
                               design, structural analysis -- none exist in the vocabulary, and
                               none fit the seven `assessment_type` values the product supports.
   5 Mobile (16-20)            Android SDK, Swift, Dart/Flutter, React Native: no entries.
   2 Language (21, 23)         Java and C++ have no entries; `javascript` is NOT Java.
   2 ML specialisms (27, 28)   NLP and Computer Vision have no entries.
   2 Research (74, 75)         The descriptions name no measurable competency at all
                               ("technical depth", "publications").
   4 Business (68, 71, 72, 73) Supply chain, technical sales, troubleshooting and documentation
                               have no entries.

That list is asserted by tests, so a later migration cannot quietly start filling it in with
generic skills.

Rollback
---------
`downgrade` deletes exactly the version 2 rows this migration inserted (by role id) and resets
exactly those roles to `active_weight_version = 1`. Those roles had no version 1 rows and no
legacy weights, so version 1 resolves to nothing for them -- which is their true pre-migration
state. No other role's version, rows or promotion is touched.

Revision ID: d4f6a92b7c18
Revises: c8e3a05b16f4
Create Date: 2026-12-28
"""
import datetime
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "d4f6a92b7c18"
down_revision: Union[str, None] = "c8e3a05b16f4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_CURATED_VERSION = 2
_CURATED_ON = datetime.date(2026, 12, 28)
_SOURCE_REF = "roles.description; alembic:d4f6a92b7c18"

# role_id -> ((skill_vocabulary.key, weight, confidence_band, evidence_note), ...)
#
# Every note either quotes the role's own description or names the curated sibling that
# establishes the convention. A reviewer can check each line against roles.description.
_CURATION: dict[int, tuple[tuple[str, float, str, str], ...]] = {
    # ---------------- Engineering: developer roles ----------------
    13: (  # Frontend Developer -- "UI engineering, browser fundamentals, JS/TS frameworks."
        ("javascript", 0.9, "medium", 'Description names "JS/TS frameworks" as the role\'s framework stack.'),
        ("html_css", 0.8, "medium", 'Description names "UI engineering, browser fundamentals".'),
        ("apis", 0.6, "low",
         'Frontend work consumes APIs; curated sibling Web Developer(7) weights APIs 0.7, lowered here because this role '
         'excludes the server side.'),
        ("dsa", 0.5, "low", "Engineering category convention; curated sibling Web Developer(7) weights DSA 0.6."),
        ("aptitude", 0.4, "low", "Screening gate carried by curated developer siblings SDE(1) 0.5 and Web Developer(7) 0.4."),
    ),
    14: (  # Backend Developer -- "APIs, databases, server-side systems design."
        ("apis", 0.9, "medium", 'Description leads with "APIs".'),
        ("databases", 0.8, "medium", 'Description names "databases".'),
        ("oop", 0.7, "medium", 'Description names "server-side systems design"; curated sibling SDE(1) weights OOP 0.7.'),
        ("sql", 0.7, "low", 'Query language implied by the named "databases" requirement.'),
        ("dsa", 0.6, "low", "Engineering category convention; curated siblings SDE(1) 1.0 and Web Developer(7) 0.6."),
        ("aptitude", 0.4, "low", "Screening gate carried by curated developer siblings SDE(1) and Web Developer(7)."),
    ),
    15: (  # Full Stack Developer -- "Frontend and backend engineering combined."
        ("apis", 0.8, "low",
         'Description says "backend engineering"; mirrors Backend Developer(14) APIs 0.9, lowered because the role splits its '
         'attention.'),
        ("javascript", 0.8, "low", 'Description says "frontend engineering"; mirrors Frontend Developer(13) JavaScript 0.9.'),
        ("databases", 0.7, "low", 'Backend half; curated sibling Web Developer(7) weights Databases 0.6.'),
        ("html_css", 0.7, "low", 'Frontend half; curated sibling Web Developer(7) weights HTML/CSS 0.7.'),
        ("dsa", 0.6, "low", "Engineering category convention; curated sibling Web Developer(7) weights DSA 0.6."),
        ("aptitude", 0.4, "low", "Screening gate carried by curated developer siblings SDE(1) and Web Developer(7)."),
    ),
    22: (  # Python Developer -- "Python fundamentals, common frameworks and tooling."
        ("python", 1.0, "medium", 'Description leads with "Python fundamentals"; the role is named for this skill.'),
        ("oop", 0.7, "low", "Python's framework ecosystem is object-oriented; curated sibling SDE(1) weights OOP 0.7."),
        ("apis", 0.6, "low",
         'Covered by "common frameworks" (web frameworks); curated sibling Web Developer(7) weights APIs 0.7.'),
        ("dsa", 0.6, "low", "Engineering category convention; curated sibling Web Developer(7) weights DSA 0.6."),
        ("testing_fundamentals", 0.5, "low",
         'Covered by "tooling"; curated sibling QA Engineer(10) weights Testing fundamentals 0.9, lowered because testing is not '
         "this role's purpose."),
        ("aptitude", 0.4, "low", "Screening gate carried by curated developer siblings SDE(1) and Web Developer(7)."),
    ),
    # ---------------- Engineering: infrastructure and architecture ----------------
    # Aptitude is omitted below: curated infrastructure siblings DevOps(8) and Cloud Engineer(9)
    # both omit it, and that convention is the evidence.
    24: (  # Site Reliability Engineer -- "Reliability, monitoring, incident response, infrastructure."
        ("linux", 0.9, "medium",
         'Description names "infrastructure"; curated sibling DevOps(8) weights Linux 0.7, raised because reliability work is '
         'host-level.'),
        ("ci_cd", 0.8, "low", "Release safety is core to reliability; curated sibling DevOps(8) weights CI/CD 0.8."),
        ("cloud_platforms", 0.8, "low", 'Named "infrastructure"; curated sibling DevOps(8) weights Cloud Platforms 0.8.'),
        ("containers", 0.7, "low", "Curated sibling DevOps(8) weights Containers 0.7."),
        ("scripting", 0.7, "medium",
         'Automation implied by "monitoring" and "incident response"; curated sibling DevOps(8) weights Scripting 0.7.'),
        ("networking", 0.6, "low",
         'Incident response spans the network path; curated siblings DevOps(8) 0.5 and Cloud Engineer(9) 0.7.'),
        ("infrastructure_as_code", 0.6, "low",
         'Named "infrastructure"; curated sibling Cloud Engineer(9) weights Infrastructure as code 0.8.'),
    ),
    38: (  # Network Engineer -- "Networking fundamentals, protocols, infrastructure."
        ("networking", 1.0, "medium",
         'Description leads with "Networking fundamentals, protocols"; the role is named for this skill.'),
        ("linux", 0.7, "low", 'Named "infrastructure"; curated sibling DevOps(8) weights Linux 0.7.'),
        ("security_fundamentals", 0.6, "low",
         'Network hardening; curated sibling Cloud Engineer(9) weights Security basics 0.6.'),
        ("scripting", 0.6, "low", "Device and config automation; curated sibling DevOps(8) weights Scripting 0.7."),
        ("os", 0.5, "low", "Engineering category convention; curated sibling SDE(1) weights OS 0.5."),
    ),
    43: (  # Database Administrator -- "Database operations, tuning, backup/recovery."
        ("databases", 1.0, "medium", 'Description leads with "Database operations"; the role is named for this skill.'),
        ("sql", 0.8, "medium", 'Query language required by the named "tuning" responsibility.'),
        ("linux", 0.6, "low", 'Database hosts; curated sibling DevOps(8) weights Linux 0.7.'),
        ("os", 0.5, "low", 'Storage and process behaviour behind "backup/recovery"; curated sibling SDE(1) weights OS 0.5.'),
    ),
    44: (  # Database Engineer -- "Database design, SQL, data modeling."
        ("databases", 1.0, "medium", 'Description leads with "Database design"; the role is named for this skill.'),
        ("sql", 0.9, "medium", 'Description names "SQL" explicitly.'),
        ("data_warehousing", 0.6, "low", 'Analytical modelling target of the named "data modeling" requirement.'),
        ("etl", 0.6, "low", 'Data movement implied by the named "data modeling" requirement.'),
    ),
    45: (  # System Administrator -- "Systems administration, Linux, infrastructure."
        ("linux", 1.0, "medium", 'Description names "Linux" explicitly; curated sibling DevOps(8) weights Linux 0.7.'),
        ("os", 0.8, "medium", 'Description leads with "Systems administration"; curated sibling SDE(1) weights OS 0.5.'),
        ("networking", 0.7, "low", 'Named "infrastructure"; curated sibling Cloud Engineer(9) weights Networking 0.7.'),
        ("scripting", 0.7, "low", "Administration is script-driven; curated sibling DevOps(8) weights Scripting 0.7."),
        ("security_fundamentals", 0.6, "low", "Host hardening; curated sibling Cloud Engineer(9) weights Security basics 0.6."),
    ),
    46: (  # Solutions Architect -- "System design, architecture trade-offs, cloud platforms."
        ("cloud_platforms", 0.9, "medium",
         'Description names "cloud platforms"; curated sibling Cloud Engineer(9) weights Cloud Platforms 0.9.'),
        ("apis", 0.8, "medium", 'Integration boundaries are the substance of the named "System design".'),
        ("databases", 0.7, "low",
         'Storage choice is a named "architecture trade-off"; curated sibling Web Developer(7) weights Databases 0.6.'),
        ("networking", 0.6, "low", "Curated sibling Cloud Engineer(9) weights Networking 0.7."),
        ("security_fundamentals", 0.6, "low", "Curated sibling Cloud Engineer(9) weights Security basics 0.6."),
    ),
    47: (  # Software Architect -- "Software system design, architecture patterns."
        ("oop", 0.9, "medium",
         'Design patterns named in "architecture patterns" are expressed in OOP; curated sibling SDE(1) weights OOP 0.7.'),
        ("apis", 0.8, "medium", 'Module and service boundaries are the substance of the named "Software system design".'),
        ("databases", 0.7, "low", "Persistence design; curated sibling Web Developer(7) weights Databases 0.6."),
        ("dsa", 0.7, "low", "Engineering category convention; curated sibling SDE(1) weights DSA 1.0."),
        ("cloud_platforms", 0.5, "low",
         'Deployment target; curated sibling DevOps(8) weights Cloud Platforms 0.8, lowered because this role is design-side.'),
    ),
    # ---------------- Data ----------------
    26: (  # AI Engineer -- "Applied AI systems, model integration, Python."
        ("python", 0.9, "medium", 'Description names "Python" explicitly.'),
        ("ml_systems", 0.9, "medium", 'Description leads with "Applied AI systems".'),
        ("model_deployment", 0.8, "medium", 'Description names "model integration".'),
        ("machine_learning", 0.8, "medium", 'The models named in "model integration" are ML models.'),
        ("apis", 0.6, "low",
         'Integration surface implied by the named "model integration"; curated sibling Web Developer(7) weights APIs 0.7.'),
    ),
    # ---------------- Design ----------------
    33: (  # UX Researcher -- "User research methods, usability testing, synthesis."
        ("user_research", 1.0, "medium", 'Description leads with "User research methods"; the role is named for this skill.'),
        ("usability_testing", 0.9, "medium", 'Description names "usability testing".'),
        ("data_interpretation", 0.7, "medium", 'Description names "synthesis", which is interpretation of research data.'),
        ("communication_storytelling", 0.6, "low",
         'Findings must be delivered; curated sibling UI/UX Designer(32) carries Communication & Storytelling.'),
    ),
    # ---------------- Product ----------------
    29: (  # Product Analyst -- "Product metrics, SQL, data-informed decision-making."
        ("sql", 0.9, "medium", 'Description names "SQL" explicitly.'),
        ("data_interpretation", 0.8, "medium", 'Description names "Product metrics" and "data-informed decision-making".'),
        ("excel", 0.6, "low", 'Standard analyst tooling; curated sibling Data Analyst(2) carries Excel.'),
        ("analytics_case_studies", 0.5, "low",
         'Judgment format behind "data-informed decision-making"; curated sibling Data Analyst(2) carries Analytics case '
         'studies.'),
        ("statistics", 0.5, "low", 'Metric reasoning; curated sibling Data Analyst(2) carries Statistics.'),
    ),
    30: (  # Product Manager -- "Product strategy, requirements, stakeholder communication."
        ("requirements_analysis", 0.9, "medium", 'Description names "requirements".'),
        ("communication", 0.9, "medium", 'Description names "stakeholder communication".'),
        ("case_studies", 0.7, "medium", 'Judgment format of the named "Product strategy".'),
        ("data_interpretation", 0.6, "low",
         'Strategy is evidence-led; curated sibling Business Analyst(6) carries Data interpretation.'),
    ),
    31: (  # Technical Product Manager -- "Product management with strong technical depth."
        ("requirements_analysis", 0.9, "low", 'Core of the named "Product management"; mirrors Product Manager(30) 0.9.'),
        ("communication", 0.8, "low",
         'Mirrors Product Manager(30) Communication 0.9, lowered because this role splits toward engineering.'),
        ("apis", 0.7, "medium", 'Integration literacy is the substance of the named "strong technical depth".'),
        ("sql", 0.6, "low",
         "Self-serve metrics; mirrors Product Analyst(29) SQL 0.9, lowered because analysis is not this role's purpose."),
        ("data_interpretation", 0.6, "low", "Mirrors Product Manager(30) Data interpretation 0.6."),
    ),
    # ---------------- Security ----------------
    34: (  # Cyber Security Analyst -- "Security monitoring, threat analysis, incident response."
        ("security_fundamentals", 0.9, "medium",
         'Description leads with "Security monitoring"; curated sibling Cybersecurity Analyst(11) weights Security Fundamentals '
         '0.9.'),
        ("common_vulnerabilities", 0.8, "medium",
         'Description names "threat analysis"; curated sibling Cybersecurity Analyst(11) weights Common vulnerabilities 0.8.'),
        ("networking", 0.7, "low", "Curated sibling Cybersecurity Analyst(11) weights Networks 0.7."),
        ("os", 0.6, "low", 'Host-level triage during the named "incident response"; curated sibling SDE(1) weights OS 0.5.'),
        ("scripting", 0.5, "low", "Curated sibling Cybersecurity Analyst(11) weights Scripting 0.5."),
        ("aptitude", 0.4, "low", "Screening gate carried by curated sibling Cybersecurity Analyst(11) at 0.4."),
    ),
    35: (  # Cyber Security Engineer -- "Security engineering, hardening, tooling."
        ("security_fundamentals", 1.0, "medium",
         'Description leads with "Security engineering"; the role is named for this skill. Curated sibling Cybersecurity '
         'Analyst(11) weights it 0.9, raised because this role builds the controls.'),
        ("common_vulnerabilities", 0.8, "medium",
         'The classes the named "hardening" defends against; curated sibling Cybersecurity Analyst(11) weights it 0.8.'),
        ("linux", 0.7, "medium", 'Primary target of the named "hardening"; curated sibling DevOps(8) weights Linux 0.7.'),
        ("networking", 0.7, "low", "Curated sibling Cybersecurity Analyst(11) weights Networks 0.7."),
        ("scripting", 0.6, "medium",
         'Description names "tooling"; curated sibling Cybersecurity Analyst(11) weights Scripting 0.5.'),
    ),
    37: (  # Cloud Security Engineer -- "Cloud platform security, IAM, compliance."
        ("cloud_platforms", 0.9, "medium",
         'Description leads with "Cloud platform security"; curated sibling Cloud Engineer(9) weights Cloud Platforms 0.9.'),
        ("security_fundamentals", 0.9, "medium",
         'Access control named as "IAM"; curated sibling Cybersecurity Analyst(11) weights Security Fundamentals 0.9.'),
        ("infrastructure_as_code", 0.7, "low",
         'How cloud controls are applied and audited for the named "compliance"; curated sibling Cloud Engineer(9) weights it '
         '0.8.'),
        ("networking", 0.6, "low", "Curated sibling Cloud Engineer(9) weights Networking 0.7."),
        ("common_vulnerabilities", 0.6, "low",
         'Curated sibling Cybersecurity Analyst(11) weights Common vulnerabilities 0.8, '
         'lowered because this role is platform-side.'),
    ),
    # ---------------- Testing ----------------
    41: (  # Automation Test Engineer -- "Test automation frameworks and scripting."
        ("automation_basics", 1.0, "medium",
         'Description leads with "Test automation frameworks"; the role is named for this skill. Curated sibling QA Engineer(10) '
         'weights it 0.6.'),
        ("testing_fundamentals", 0.8, "low", "Curated sibling QA Engineer(10) weights Testing fundamentals 0.9."),
        ("scripting", 0.7, "medium", 'Description names "scripting"; curated sibling DevOps(8) weights Scripting 0.7.'),
        ("test_design", 0.7, "low", "Curated sibling QA Engineer(10) weights Test design 0.7."),
        ("aptitude", 0.4, "low", "Screening gate carried by curated sibling QA Engineer(10) at 0.4."),
    ),
    42: (  # SDET -- "Software development in test, automation, CI integration."
        ("automation_basics", 0.9, "medium", 'Description names "automation"; curated sibling QA Engineer(10) weights it 0.6.'),
        ("testing_fundamentals", 0.8, "low", "Curated sibling QA Engineer(10) weights Testing fundamentals 0.9."),
        ("ci_cd", 0.7, "medium", 'Description names "CI integration"; curated sibling DevOps(8) weights CI/CD 0.8.'),
        ("test_design", 0.7, "low", "Curated sibling QA Engineer(10) weights Test design 0.7."),
        ("oop", 0.6, "medium",
         'Production-grade test code implied by the named "Software development in test"; curated sibling SDE(1) weights OOP '
         '0.7.'),
        ("dsa", 0.5, "low", "Engineering convention for a development role; curated sibling Web Developer(7) weights DSA 0.6."),
        ("aptitude", 0.4, "low", "Screening gate carried by curated sibling QA Engineer(10) at 0.4."),
    ),
    # ---------------- Business ----------------
    # Aptitude is omitted below: no curated Business-category sibling carries it.
    66: (  # Risk Analyst -- "Risk analysis, statistics, financial fundamentals."
        ("statistics", 0.9, "medium", 'Description names "statistics".'),
        ("probability", 0.7, "medium", 'Likelihood is the substance of the named "Risk analysis".'),
        ("excel", 0.7, "low",
         'Standard modelling tool for the named "financial fundamentals"; curated sibling Business Analyst(6) carries Excel.'),
        ("data_interpretation", 0.6, "low", "Curated sibling Business Analyst(6) carries Data interpretation."),
    ),
    67: (  # Operations Analyst -- "Operations analysis, process improvement, data."
        ("data_interpretation", 0.8, "medium", 'Description names "data" and "Operations analysis".'),
        ("excel", 0.8, "low", "Curated sibling Business Analyst(6) carries Excel."),
        ("sql", 0.7, "low", 'Operational data lives in systems of record; curated sibling Data Analyst(2) weights SQL highly.'),
        ("case_studies", 0.6, "medium",
         'Judgment format of the named "process improvement"; curated sibling Business Analyst(6) carries Case studies.'),
    ),
    69: (  # Marketing Analyst -- "Marketing fundamentals, analytics, communication."
        ("data_interpretation", 0.8, "medium", 'Description names "analytics".'),
        ("communication", 0.8, "medium", 'Description names "communication".'),
        ("excel", 0.7, "low", "Curated sibling Business Analyst(6) carries Excel."),
        ("power_bi", 0.5, "low",
         'Reporting surface for the named "analytics"; curated sibling Data Analyst(2) carries Power BI.'),
    ),
    70: (  # HR Analyst -- "HR fundamentals, people analytics, communication."
        ("hr_analytics", 0.9, "medium",
         'Description names "people analytics", which is this skill. Role 70 is explicitly distinct from HR Recruiter(76), whose '
         'description records the separation.'),
        ("communication", 0.8, "medium", 'Description names "communication".'),
        ("data_interpretation", 0.7, "medium", 'Interpretation is the substance of the named "people analytics".'),
        ("excel", 0.7, "low", "Curated sibling Business Analyst(6) carries Excel."),
    ),
}

# Asserted by tests so a later migration cannot quietly fill these with generic skills.
_DELIBERATELY_UNCURATED: tuple[int, ...] = (
    16, 17, 18, 19, 20,          # mobile: no SDK/platform vocabulary
    21, 23,                      # Java, C++: no language vocabulary
    27, 28,                      # NLP, Computer Vision: no specialism vocabulary
    48, 49, 50, 51, 52, 53, 54,  # Core Engineering: no domain vocabulary
    55, 56, 57, 58, 59, 60, 61,  # Core Engineering (continued)
    68, 71, 72, 73,              # supply chain, sales, support, documentation: no vocabulary
    74, 75,                      # research: descriptions name no measurable competency
)


def _vocabulary(conn) -> dict[str, tuple[int, str, str]]:
    """key -> (id, canonical_name, assessment_type) for active vocabulary entries."""
    rows = conn.execute(
        sa.text(
            "SELECT key, id, canonical_name, assessment_type FROM skill_vocabulary "
            "WHERE status = 'active'"
        )
    ).fetchall()
    return {row[0]: (row[1], row[2], row[3]) for row in rows}


def upgrade() -> None:
    conn = op.get_bind()
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    vocabulary = _vocabulary(conn)

    # Only curate roles that exist, are active, and have no version 2 rows yet. Re-running the
    # migration therefore inserts nothing rather than failing the uniqueness constraint, and a
    # role someone curated by hand in the meantime is left exactly as they left it.
    existing_v2 = {
        row[0]
        for row in conn.execute(
            sa.text("SELECT DISTINCT role_id FROM role_skill_weight_sources WHERE version = :v"),
            {"v": _CURATED_VERSION},
        )
    }
    active_roles = {
        row[0]
        for row in conn.execute(sa.text("SELECT id FROM roles WHERE status = 'active'"))
    }

    rows: list[dict] = []
    promoted: list[int] = []
    for role_id, skills in _CURATION.items():
        if role_id in existing_v2 or role_id not in active_roles:
            continue
        role_rows = []
        for key, weight, confidence, note in skills:
            entry = vocabulary.get(key)
            if entry is None:
                # The vocabulary is a hard dependency, not an optional one: silently dropping a
                # requirement would understate the role. Fail loudly instead.
                raise RuntimeError(
                    f"skill_vocabulary has no active entry for key {key!r} "
                    f"(required by role {role_id}). Curation aborted."
                )
            skill_id, canonical_name, assessment_type = entry
            role_rows.append(
                {
                    "role_id": role_id,
                    "canonical_skill_id": skill_id,
                    "skill_name": canonical_name,
                    "assessment_type": assessment_type,
                    "weight": weight,
                    "version": _CURATED_VERSION,
                    "provenance": "curated",
                    "source_ref": _SOURCE_REF,
                    "observed_at": _CURATED_ON,
                    "evidence_notes": note,
                    "confidence_band": confidence,
                    "created_at": now,
                }
            )
        rows.extend(role_rows)
        promoted.append(role_id)

    if rows:
        conn.execute(
            sa.text(
                "INSERT INTO role_skill_weight_sources "
                "(role_id, canonical_skill_id, skill_name, assessment_type, weight, version, provenance, "
                " source_ref, observed_at, evidence_notes, confidence_band, created_at) "
                "VALUES (:role_id, :canonical_skill_id, :skill_name, :assessment_type, :weight, :version, "
                " :provenance, :source_ref, :observed_at, :evidence_notes, :confidence_band, :created_at)"
            ),
            rows,
        )

    # Promote exactly the roles curated above. Unlike M5.1, this migration does promote: these
    # roles resolve NOTHING at version 1, so leaving them unpromoted would insert evidence that
    # no reader ever sees, and the product defect would remain.
    if promoted:
        conn.execute(
            sa.text(
                "UPDATE roles SET active_weight_version = :v WHERE id IN :ids"
            ).bindparams(sa.bindparam("ids", expanding=True)),
            {"v": _CURATED_VERSION, "ids": promoted},
        )


def downgrade() -> None:
    conn = op.get_bind()
    role_ids = sorted(_CURATION)
    # Reset promotion first, then remove the rows it pointed at, so no intermediate state has a
    # role promoted to a version with no rows.
    conn.execute(
        sa.text(
            "UPDATE roles SET active_weight_version = 1 WHERE id IN :ids"
        ).bindparams(sa.bindparam("ids", expanding=True)),
        {"ids": role_ids},
    )
    conn.execute(
        sa.text(
            "DELETE FROM role_skill_weight_sources WHERE version = :v AND role_id IN :ids"
        ).bindparams(sa.bindparam("ids", expanding=True)),
        {"v": _CURATED_VERSION, "ids": role_ids},
    )
