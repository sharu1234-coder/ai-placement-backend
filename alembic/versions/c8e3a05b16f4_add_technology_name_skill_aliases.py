"""add technology name skill aliases

TALVIORA AI M5.3 Phase B4. Teaches the skill vocabulary the technology names students actually
type, so existing curated resources become reachable by the words on a real resume.

The gap this closes. M5.1 seeded `skill_aliases` from the 42 skill strings already present in
`role_skill_weights` plus 18 display phrases from Career Path's ROLE_FAMILIES. Both sources are
*internal vocabulary*: they describe how this product names a skill, never how a student names
it. So "PostgreSQL" -- the subject of two curated resources, one of them filed under Databases
and one under SQL -- resolved to nothing at all, because no alias, and no canonical entry,
contained the string. `skill_vocabulary.resolve` is alias-table driven and has no fuzzy path, so
a name that is not in this table is simply unknown, and
`learning_resources._query_for_skills` returns an empty list for it.

**No resource row is created, changed or deactivated by this revision.** Not one URL is added.
Everything below makes already-curated, already-reviewed content findable under another name;
the catalogue itself is untouched. Authoring new resources requires real URLs that have been
looked at, which is a separate piece of work with a separate gate
(`scripts/reverify_learning_resources.py`), and inventing a plausible-looking URL here would be
precisely the failure the M5.2 rules forbid.

What an alias is allowed to assert
----------------------------------
Exactly one thing: *this name denotes an instance of that skill*. Docker is containerisation;
PostgreSQL is a database; Terraform is infrastructure as code. Where that relation does not
hold, no alias is written however tempting the adjacency:

  * `tableau` is NOT aliased to Power BI. The ROLE_FAMILIES prose reads "Power BI or Tableau",
    but the canonical skill is Power BI and the one curated resource is Microsoft's. Aliasing
    Tableau to it would answer "show me Tableau material" with a different product's
    documentation -- a wrong answer dressed as a match, which is worse than the honest empty
    state M5.2 built for exactly this case.
  * `redis` is NOT aliased to Databases. It is a database by type, but it is taught and hired
    for as a cache, and the one Databases resource is PostgreSQL's manual, which would not
    serve the question.
  * No alias is written for `aptitude`, `case studies`, `analytics case studies`,
    `data interpretation` or `requirements analysis`. Those five are genuine *content* gaps --
    five of the thirteen measurable roles have no resource for Aptitude -- and an alias cannot
    manufacture material that was never curated. Renaming a hole does not fill it.

Reversibility. `downgrade` deletes exactly the aliases named here, matched on
`alias_folded` and restricted to `source = 'manual'`, so a hand-added alias that happens to
share a spelling is left alone. No canonical entry, no weight and no resource is touched in
either direction.

Revision ID: c8e3a05b16f4
Revises: b7c2f9e41d83
Create Date: 2026-12-28
"""
import datetime
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "c8e3a05b16f4"
down_revision: Union[str, None] = "b7c2f9e41d83"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _fold(value: str) -> str:
    """Must stay identical to `skill_vocabulary.fold_skill_name` and to the `_fold` helpers in
    b2d5fa31c742 and c3e60b42d853, which populated this column originally."""
    return " ".join(value.split()).casefold()


#: canonical skill key -> the technology names that denote an instance of it.
#:
#: Every entry answers "is X a kind of Y?" with an unambiguous yes. Abbreviations and spelling
#: variants of the canonical name itself are included for the same reason: "k8s" and
#: "object oriented programming" are what students write.
_ALIASES: dict[str, tuple[str, ...]] = {
    "databases": (
        "PostgreSQL",
        "Postgres",
        "psql",
        "MySQL",
        "MongoDB",
        "SQLite",
        "MariaDB",
        "RDBMS",
        "Relational databases",
    ),
    "sql": ("T-SQL", "PL/SQL", "PLSQL", "Structured Query Language"),
    "containers": ("Docker", "Kubernetes", "k8s", "Containerisation", "Containerization"),
    "cloud_platforms": (
        "AWS",
        "Amazon Web Services",
        "Azure",
        "Microsoft Azure",
        "GCP",
        "Google Cloud",
        "Google Cloud Platform",
    ),
    "infrastructure_as_code": ("Terraform", "IaC", "CloudFormation", "Ansible"),
    "ci_cd": (
        "Jenkins",
        "GitHub Actions",
        "GitLab CI",
        "Continuous integration",
        "Continuous delivery",
        "Continuous deployment",
    ),
    "scripting": ("Bash", "Shell scripting", "Shell"),
    "python": ("pandas", "NumPy"),
    "machine_learning": ("TensorFlow", "PyTorch", "scikit-learn", "sklearn", "Keras", "ML"),
    # Bare "Node" is deliberately absent: it is a common word in the DSA material this same
    # vocabulary serves ("linked list node"), and the runtime is written "Node.js" on a resume.
    "javascript": ("JS", "TypeScript", "Node.js", "NodeJS"),
    "automation_basics": ("Selenium", "Cypress", "Playwright"),
    "testing_fundamentals": ("JUnit", "pytest", "Jest", "Unit testing"),
    "linux": ("Unix", "UNIX/Linux"),
    "os": ("Operating systems", "Operating system"),
    "dsa": ("Data structures", "Algorithms", "Data structures and algorithms"),
    "oop": ("Object oriented programming", "Object-oriented programming"),
    "apis": ("REST", "REST APIs", "RESTful APIs", "API", "GraphQL"),
    "networking": ("Computer networks", "TCP/IP"),
    "excel": ("Microsoft Excel", "Spreadsheets"),
    "power_bi": ("PowerBI",),
    "statistics": ("Stats",),
    "spark": ("Apache Spark", "PySpark"),
    "etl": ("Extract transform load",),
    "html_css": ("HTML", "CSS"),
}


def _rows_to_insert(connection) -> list[dict]:
    """Resolve canonical keys to ids and drop anything already present.

    Skipping rather than failing on an existing `alias_folded`: this revision must be safe to
    run against a database where a maintainer has already added one of these by hand, and the
    column carries a UNIQUE constraint that would otherwise abort the whole upgrade.
    """
    vocabulary = {
        key: id_
        for key, id_ in connection.execute(sa.text("SELECT key, id FROM skill_vocabulary")).all()
    }
    existing = {
        folded
        for (folded,) in connection.execute(sa.text("SELECT alias_folded FROM skill_aliases")).all()
    }
    now = datetime.datetime.now(datetime.timezone.utc)

    pending: list[dict] = []
    claimed: set[str] = set()
    for key, aliases in _ALIASES.items():
        canonical_id = vocabulary.get(key)
        if canonical_id is None:
            # A vocabulary that does not contain this skill is not an error to abort on: the
            # alias simply has nothing to point at. Reported by the accompanying test rather
            # than crashing an upgrade.
            continue
        for alias in aliases:
            folded = _fold(alias)
            if folded in existing or folded in claimed:
                continue
            claimed.add(folded)
            pending.append(
                {
                    "canonical_skill_id": canonical_id,
                    "alias": alias,
                    "alias_folded": folded,
                    "source": "manual",
                    "created_at": now,
                }
            )
    return pending


def upgrade() -> None:
    connection = op.get_bind()
    pending = _rows_to_insert(connection)
    if not pending:
        return
    connection.execute(
        sa.text(
            "INSERT INTO skill_aliases (canonical_skill_id, alias, alias_folded, source, created_at) "
            "VALUES (:canonical_skill_id, :alias, :alias_folded, :source, :created_at)"
        ),
        pending,
    )


def downgrade() -> None:
    connection = op.get_bind()
    folded = sorted({_fold(alias) for aliases in _ALIASES.values() for alias in aliases})
    if not folded:
        return
    # Restricted to source='manual' so an alias a maintainer later recorded from the weight data
    # or the role catalogue under one of these spellings survives the downgrade.
    connection.execute(
        sa.text(
            "DELETE FROM skill_aliases WHERE source = 'manual' AND alias_folded IN :folded"
        ).bindparams(sa.bindparam("folded", expanding=True)),
        {"folded": folded},
    )
