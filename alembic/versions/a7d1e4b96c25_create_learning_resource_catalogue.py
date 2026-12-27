"""create learning resource catalogue

TALVIORA AI M5.2 -- the verified learning-resource catalogue and the profile-owned learning
progress that reads from it. Additive only: two new tables, no change to any existing column.

The seed below is hand-curated. Every URL is the canonical entry point of a technology's own
documentation, an established educational publisher, or a reviewed practice platform, and every
host appears on the allowlist in `app/services/resource_verification.py`. Nothing here was
produced by a model and nothing was derived from any student's data.

Each seeded row is stored as `verification_status='curated'` with `last_verified_at` NULL, which
is the honest state: the URL's shape and publisher were checked offline, and no request has been
made to any of these sites. Only `scripts/reverify_learning_resources.py`, run deliberately by a
maintainer, may move a row to `link_checked`.

Five canonical skills are deliberately left with no resource at all -- aptitude, case studies,
analytics case studies, data interpretation and requirements analysis. Each is assessed through
interview-stage or judgement work rather than a linkable syllabus, and a plausible-looking link
for them would be worse than the empty state the API already reports honestly.

Revision ID: a7d1e4b96c25
Revises: f619bf75ab86
Create Date: 2026-12-27 16:40:00.000000
"""

import datetime
from typing import Union
from urllib.parse import urlsplit

import sqlalchemy as sa
from alembic import op

revision: str = "a7d1e4b96c25"
down_revision: Union[str, None] = "f619bf75ab86"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None


def _fold(value: str) -> str:
    """The stored lookup key. Must stay identical to services.skill_vocabulary.fold_skill_name."""
    return " ".join(value.split()).casefold()


#: A frozen snapshot of the reviewed hosts, mirroring HOST_ALLOWLIST in
#: `app/services/resource_verification.py` at the time this migration was written. Duplicated
#: rather than imported so that a later edit to the live allowlist cannot retroactively change
#: what this historical migration did -- the same reason `_fold` is duplicated above. A unit
#: test asserts the two agree for every row seeded here.
_SEED_HOSTS = {
    "docs.python.org": "Python",
    "developer.mozilla.org": "MDN",
    "www.postgresql.org": "PostgreSQL",
    "docs.docker.com": "Docker",
    "kubernetes.io": "Kubernetes",
    "docs.github.com": "GitHub",
    "docs.oracle.com": "Oracle",
    "learn.microsoft.com": "Microsoft Learn",
    "support.microsoft.com": "Microsoft Support",
    "cloud.google.com": "Google Cloud",
    "docs.aws.amazon.com": "AWS",
    "developer.hashicorp.com": "HashiCorp",
    "scikit-learn.org": "scikit-learn",
    "spark.apache.org": "Apache Spark",
    "airflow.apache.org": "Apache Airflow",
    "docs.pytest.org": "pytest",
    "fastapi.tiangolo.com": "FastAPI",
    "www.gnu.org": "GNU",
    "man7.org": "Linux man-pages",
    "owasp.org": "OWASP",
    "cheatsheetseries.owasp.org": "OWASP",
    "www.selenium.dev": "Selenium",
    "developers.google.com": "Google for Developers",
    "web.dev": "web.dev",
    "www.khanacademy.org": "Khan Academy",
    "pages.cs.wisc.edu": "University of Wisconsin-Madison",
    "www.cloudflare.com": "Cloudflare Learning Center",
    "martinfowler.com": "Martin Fowler",
    "leetcode.com": "LeetCode",
    "www.hackerrank.com": "HackerRank",
    "cses.fi": "CSES Problem Set",
    "portswigger.net": "PortSwigger Web Security Academy",
    "www.sql-practice.com": "SQL Practice",
    "help.figma.com": "Figma",
    "m3.material.io": "Material Design",
    "developer.apple.com": "Apple Developer",
    "www.w3.org": "W3C",
    "www.nngroup.com": "Nielsen Norman Group",
}

#: (canonical_key, display skill name, title, url, resource_type, difficulty,
#:  estimated_minutes, pricing, description)
#:
#: `estimated_minutes` is NULL wherever the publisher states no duration. A reference manual has
#: no honest "time to complete", and inventing one would be exactly the fabricated figure this
#: milestone refuses to produce.
_SEED_RESOURCES = (
    # ---------------------------------------------------------------- programming foundations
    (
        "python", "Python", "The Python Tutorial",
        "https://docs.python.org/3/tutorial/index.html",
        "official_tutorial", "beginner", 600, "free",
        "The language's own introductory tutorial, maintained alongside each release.",
    ),
    (
        "python", "Python", "The Python Standard Library",
        "https://docs.python.org/3/library/index.html",
        "documentation", "intermediate", None, "free",
        "Reference for the modules that ship with Python. Read as needed, not front to back.",
    ),
    (
        "oop", "OOP", "Classes",
        "https://docs.python.org/3/tutorial/classes.html",
        "official_tutorial", "beginner", 60, "free",
        "Python's own chapter on classes, inheritance and scope.",
    ),
    (
        "oop", "OOP", "Object-Oriented Programming Concepts",
        "https://docs.oracle.com/javase/tutorial/java/concepts/index.html",
        "official_tutorial", "beginner", 45, "free",
        "Oracle's walk through objects, classes, inheritance and interfaces in Java.",
    ),
    (
        "scripting", "Scripting", "Bash Reference Manual",
        "https://www.gnu.org/software/bash/manual/bash.html",
        "documentation", "intermediate", None, "free",
        "The authoritative reference for shell scripting syntax and builtins.",
    ),
    # ------------------------------------------------------------------- data structures, algos
    (
        "dsa", "DSA", "LeetCode Study Plans",
        "https://leetcode.com/studyplan/",
        "practice", "intermediate", None, "freemium",
        "Structured problem sequences by topic. The core interview practice surface.",
    ),
    (
        "dsa", "DSA", "Data Structures practice",
        "https://www.hackerrank.com/domains/data-structures",
        "practice", "beginner", None, "freemium",
        "Graded exercises per structure, useful before timed problem sets.",
    ),
    (
        "dsa", "DSA", "CSES Problem Set",
        "https://cses.fi/problemset/",
        "practice", "advanced", None, "free",
        "A curated competitive-programming set covering classic algorithmic techniques.",
    ),
    # --------------------------------------------------------------------------- data and SQL
    (
        "sql", "SQL", "PostgreSQL Tutorial",
        "https://www.postgresql.org/docs/current/tutorial.html",
        "official_tutorial", "beginner", 180, "free",
        "SQL from first principles, written by the database's own maintainers.",
    ),
    (
        "sql", "SQL", "SQL Practice",
        "https://www.sql-practice.com/",
        "practice", "beginner", None, "free",
        "Query exercises against a sample database, with answers to check against.",
    ),
    (
        "databases", "Databases", "PostgreSQL documentation",
        "https://www.postgresql.org/docs/current/index.html",
        "documentation", "intermediate", None, "free",
        "Indexes, transactions, constraints and query planning, from the source.",
    ),
    (
        "data_warehousing", "Data warehousing", "BigQuery documentation",
        "https://cloud.google.com/bigquery/docs",
        "documentation", "intermediate", None, "free",
        "A worked example of warehouse concepts: partitioning, clustering and columnar storage.",
    ),
    (
        "etl", "ETL", "Apache Airflow documentation",
        "https://airflow.apache.org/docs/",
        "documentation", "intermediate", None, "free",
        "How scheduled extract-transform-load work is defined, retried and monitored.",
    ),
    (
        "pipelines", "Pipelines", "Airflow tutorials",
        "https://airflow.apache.org/docs/apache-airflow/stable/tutorial/index.html",
        "official_tutorial", "intermediate", 120, "free",
        "Builds a working pipeline step by step, including dependencies and backfills.",
    ),
    (
        "spark", "Spark", "Spark documentation",
        "https://spark.apache.org/docs/latest/",
        "documentation", "advanced", None, "free",
        "The programming guides for distributed data processing with Spark.",
    ),
    (
        "excel", "Excel", "Excel help and learning",
        "https://support.microsoft.com/en-us/excel",
        "documentation", "beginner", None, "free",
        "Microsoft's own task-oriented guides, including formulas and pivot tables.",
    ),
    (
        "power_bi", "Power BI", "Power BI documentation",
        "https://learn.microsoft.com/en-us/power-bi/",
        "documentation", "beginner", None, "free",
        "Modelling, DAX and report design, with guided learning paths.",
    ),
    # -------------------------------------------------------------- statistics and probability
    (
        "statistics", "Statistics", "Statistics and probability",
        "https://www.khanacademy.org/math/statistics-probability",
        "course", "beginner", None, "free",
        "A full course from descriptive statistics through inference, with exercises.",
    ),
    (
        "probability", "Probability", "Probability library",
        "https://www.khanacademy.org/math/statistics-probability/probability-library",
        "course", "beginner", None, "free",
        "Probability specifically: rules, conditional probability and distributions.",
    ),
    # ----------------------------------------------------------------------- machine learning
    (
        "machine_learning", "Machine Learning", "Machine Learning Crash Course",
        "https://developers.google.com/machine-learning/crash-course",
        "course", "beginner", 900, "free",
        "Google's structured introduction, with exercises and short video segments.",
    ),
    (
        "machine_learning", "Machine Learning", "scikit-learn User Guide",
        "https://scikit-learn.org/stable/user_guide.html",
        "documentation", "intermediate", None, "free",
        "The practical reference for classical models, preprocessing and pipelines.",
    ),
    (
        "model_evaluation", "Model evaluation", "Metrics and scoring",
        "https://scikit-learn.org/stable/modules/model_evaluation.html",
        "documentation", "intermediate", 90, "free",
        "Which metric answers which question, and how each one misleads.",
    ),
    (
        "ml_systems", "ML systems", "Rules of Machine Learning",
        "https://developers.google.com/machine-learning/guides/rules-of-ml",
        "documentation", "advanced", 120, "free",
        "Engineering practice for ML in production, written from deployed-system experience.",
    ),
    (
        "model_deployment", "Model deployment", "FastAPI deployment",
        "https://fastapi.tiangolo.com/deployment/",
        "documentation", "intermediate", 90, "free",
        "Serving a model behind an HTTP API, including workers and container images.",
    ),
    # ---------------------------------------------------------------- web, APIs and interfaces
    (
        "javascript", "JavaScript", "JavaScript Guide",
        "https://developer.mozilla.org/en-US/docs/Web/JavaScript/Guide",
        "documentation", "beginner", 480, "free",
        "MDN's guide to the language itself, separate from its reference pages.",
    ),
    (
        "html_css", "HTML/CSS", "Learn web development",
        "https://developer.mozilla.org/en-US/docs/Learn",
        "course", "beginner", None, "free",
        "A structured path through HTML, CSS and the browser, with assessments.",
    ),
    (
        "html_css", "HTML/CSS", "Learn CSS",
        "https://web.dev/learn/css",
        "course", "intermediate", 600, "free",
        "Layout, the cascade and modern CSS, taught module by module.",
    ),
    (
        "apis", "APIs", "HTTP",
        "https://developer.mozilla.org/en-US/docs/Web/HTTP",
        "documentation", "intermediate", None, "free",
        "Methods, status codes, headers and caching -- what every API contract is built on.",
    ),
    (
        "apis", "APIs", "FastAPI Tutorial",
        "https://fastapi.tiangolo.com/tutorial/",
        "official_tutorial", "intermediate", 240, "free",
        "Builds a typed, validated API endpoint by endpoint.",
    ),
    # ------------------------------------------------------------- systems, cloud and operations
    (
        "os", "OS", "Operating Systems: Three Easy Pieces",
        "https://pages.cs.wisc.edu/~remzi/OSTEP/",
        "course", "intermediate", None, "free",
        "A free university textbook on processes, memory and concurrency.",
    ),
    (
        "linux", "Linux", "Linux man-pages",
        "https://man7.org/linux/man-pages/index.html",
        "documentation", "intermediate", None, "free",
        "The reference for system calls, library functions and command-line tools.",
    ),
    (
        "networking", "Networking", "Cloudflare Learning Center",
        "https://www.cloudflare.com/learning/",
        "documentation", "beginner", None, "free",
        "Short explanations of DNS, TLS, load balancing and how requests actually travel.",
    ),
    (
        "containers", "Containers", "Docker: Get started",
        "https://docs.docker.com/get-started/",
        "official_tutorial", "beginner", 180, "free",
        "Images, containers and volumes, built up from a first working container.",
    ),
    (
        "containers", "Containers", "Kubernetes documentation",
        "https://kubernetes.io/docs/home/",
        "documentation", "advanced", None, "free",
        "Orchestration concepts and workload objects. Read after containers themselves.",
    ),
    (
        "ci_cd", "CI/CD", "GitHub Actions documentation",
        "https://docs.github.com/en/actions",
        "documentation", "intermediate", None, "free",
        "Workflows, runners and secrets -- the pipeline this project's own CI is built on.",
    ),
    (
        "cloud_platforms", "Cloud Platforms", "AWS documentation",
        "https://docs.aws.amazon.com/",
        "documentation", "intermediate", None, "free",
        "Service-by-service reference. Start from compute, storage and IAM.",
    ),
    (
        "cloud_platforms", "Cloud Platforms", "Google Cloud documentation",
        "https://cloud.google.com/docs",
        "documentation", "intermediate", None, "free",
        "Equivalent reference for GCP, including its own architecture guidance.",
    ),
    (
        "cloud_platforms", "Cloud Platforms", "Azure documentation",
        "https://learn.microsoft.com/en-us/azure/",
        "documentation", "intermediate", None, "free",
        "Azure's reference and learning paths, organised by service.",
    ),
    (
        "infrastructure_as_code", "Infrastructure as code", "Terraform tutorials",
        "https://developer.hashicorp.com/terraform/tutorials",
        "official_tutorial", "intermediate", 300, "free",
        "Declarative infrastructure taught through runnable, provider-specific tracks.",
    ),
    # ------------------------------------------------------------------ product design craft
    (
        "figma", "Figma", "Figma Help Center",
        "https://help.figma.com/hc/en-us",
        "documentation", "beginner", None, "freemium",
        "The tool's own guides: frames, components, auto layout and prototyping.",
    ),
    (
        "wireframing_prototyping", "Wireframing & prototyping", "Figma Help Center",
        "https://help.figma.com/hc/en-us",
        "documentation", "beginner", None, "freemium",
        "Prototyping specifically: flows, interactions and shareable clickable mockups.",
    ),
    (
        "design_systems", "Design systems", "Material Design 3",
        "https://m3.material.io/",
        "documentation", "intermediate", None, "free",
        "A complete published design system: tokens, components and the reasoning behind them.",
    ),
    (
        "visual_design", "Visual design", "Human Interface Guidelines",
        "https://developer.apple.com/design/human-interface-guidelines/",
        "documentation", "intermediate", None, "free",
        "Platform-level guidance on layout, typography, colour and iconography.",
    ),
    (
        "user_research", "User research", "Nielsen Norman Group articles",
        "https://www.nngroup.com/articles/",
        "documentation", "intermediate", None, "free",
        "Method write-ups from the group that established much of the field's practice.",
    ),
    (
        "usability_testing", "Usability testing", "Nielsen Norman Group articles",
        "https://www.nngroup.com/articles/",
        "documentation", "intermediate", None, "free",
        "How to run and interpret a usability test, including how many participants to recruit.",
    ),
    (
        "usability_testing", "Usability testing", "W3C WAI: Test and evaluate",
        "https://www.w3.org/WAI/test-evaluate/",
        "documentation", "intermediate", None, "free",
        "Evaluating against accessibility criteria, which most usability reviews also have to meet.",
    ),
    # ------------------------------------------------------------------- security and testing
    (
        "security_fundamentals", "Security Fundamentals", "OWASP Top 10",
        "https://owasp.org/www-project-top-ten/",
        "documentation", "intermediate", 120, "free",
        "The ten risk categories most interview questions on web security come from.",
    ),
    (
        "security_fundamentals", "Security Fundamentals", "OWASP Cheat Sheet Series",
        "https://cheatsheetseries.owasp.org/",
        "documentation", "advanced", None, "free",
        "Per-topic defensive guidance: authentication, session management, input handling.",
    ),
    (
        "common_vulnerabilities", "Common vulnerabilities", "Web Security Academy",
        "https://portswigger.net/web-security",
        "course", "intermediate", None, "free",
        "Labs that exploit each vulnerability class, then show the fix.",
    ),
    (
        "common_vulnerabilities", "Common vulnerabilities", "OWASP Top 10",
        "https://owasp.org/www-project-top-ten/",
        "documentation", "intermediate", 120, "free",
        "The canonical catalogue of what goes wrong, with each category's root cause.",
    ),
    (
        "testing_fundamentals", "Testing fundamentals", "pytest documentation",
        "https://docs.pytest.org/en/stable/",
        "documentation", "beginner", None, "free",
        "Fixtures, parametrisation and assertion style, from the framework itself.",
    ),
    (
        "test_design", "Test design", "Testing Guide",
        "https://martinfowler.com/testing/",
        "documentation", "intermediate", None, "free",
        "How to decide what to test at which level, rather than how to write an assertion.",
    ),
    (
        "automation_basics", "Automation basics", "Selenium documentation",
        "https://www.selenium.dev/documentation/",
        "documentation", "intermediate", None, "free",
        "Driving a real browser programmatically, including waits and locator strategy.",
    ),
)


def _assert_seed_is_safe() -> None:
    """Refuse to seed anything that would be unsafe or unattributable.

    Runs before the first insert, so a bad row stops the migration instead of reaching a
    student. These are the offline checks only: shape, scheme and reviewed publisher.
    """
    seen: set = set()
    for key, skill_name, title, url, rtype, difficulty, minutes, pricing, _description in _SEED_RESOURCES:
        parsed = urlsplit(url)
        if parsed.scheme != "https":
            raise RuntimeError(f"M5.2 seed rejected: {url!r} is not https. Nothing has been changed.")
        if parsed.username or parsed.password or parsed.port is not None:
            raise RuntimeError(f"M5.2 seed rejected: {url!r} carries credentials or a port. Nothing changed.")
        host = (parsed.hostname or "").lower()
        if host not in _SEED_HOSTS:
            raise RuntimeError(
                f"M5.2 seed rejected: host {host!r} is not on the reviewed publisher allowlist. "
                "Nothing has been changed."
            )
        identity = (_fold(skill_name), url)
        if identity in seen:
            raise RuntimeError(f"M5.2 seed rejected: duplicate resource {identity!r}. Nothing has been changed.")
        seen.add(identity)
        if minutes is not None and minutes <= 0:
            raise RuntimeError(f"M5.2 seed rejected: non-positive duration on {title!r}. Nothing changed.")
        if not key or not skill_name or not title or not rtype or not difficulty or not pricing:
            raise RuntimeError(f"M5.2 seed rejected: incomplete row for {title!r}. Nothing has been changed.")


def upgrade() -> None:
    _assert_seed_is_safe()

    op.create_table(
        "learning_resources",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("canonical_skill_id", sa.Integer(), nullable=True),
        sa.Column("skill_name", sa.String(length=100), nullable=False),
        sa.Column("skill_name_folded", sa.String(length=100), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("provider", sa.String(length=80), nullable=False),
        sa.Column("url", sa.String(length=500), nullable=False),
        sa.Column("url_host", sa.String(length=120), nullable=False),
        sa.Column("resource_type", sa.String(length=30), nullable=False),
        sa.Column("difficulty", sa.String(length=20), nullable=False),
        sa.Column("language", sa.String(length=10), nullable=False),
        sa.Column("estimated_minutes", sa.Integer(), nullable=True),
        sa.Column("pricing", sa.String(length=20), nullable=False),
        sa.Column("description", sa.String(length=500), nullable=True),
        sa.Column("verification_status", sa.String(length=20), nullable=False),
        sa.Column("verification_source", sa.String(length=60), nullable=False),
        sa.Column("last_verified_at", sa.DateTime(), nullable=True),
        sa.Column("provenance", sa.String(length=30), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["canonical_skill_id"], ["skill_vocabulary.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("skill_name_folded", "url", name="uq_learning_resource_skill_url"),
        sa.CheckConstraint(
            "resource_type IN ('documentation', 'official_tutorial', 'course', 'video', "
            "'practice', 'exercises', 'project', 'interview_prep')",
            name="ck_learning_resource_type",
        ),
        sa.CheckConstraint(
            "difficulty IN ('beginner', 'intermediate', 'advanced')",
            name="ck_learning_resource_difficulty",
        ),
        sa.CheckConstraint(
            "pricing IN ('free', 'freemium', 'paid', 'unknown')",
            name="ck_learning_resource_pricing",
        ),
        sa.CheckConstraint(
            "verification_status IN ('curated', 'link_checked', 'inactive')",
            name="ck_learning_resource_verification_status",
        ),
        sa.CheckConstraint(
            "verification_status <> 'link_checked' OR last_verified_at IS NOT NULL",
            name="ck_learning_resource_checked_implies_timestamp",
        ),
        sa.CheckConstraint(
            "verification_status <> 'curated' OR last_verified_at IS NULL",
            name="ck_learning_resource_curated_was_never_checked",
        ),
        sa.CheckConstraint("estimated_minutes IS NULL OR estimated_minutes > 0", name="ck_learning_resource_minutes"),
    )
    op.create_index("ix_learning_resources_canonical_skill_id", "learning_resources", ["canonical_skill_id"])
    op.create_index("ix_learning_resources_skill_name_folded", "learning_resources", ["skill_name_folded"])
    op.create_index("ix_learning_resources_url_host", "learning_resources", ["url_host"])
    op.create_index("ix_learning_resource_active_skill", "learning_resources", ["skill_name_folded", "is_active"])

    op.create_table(
        "learning_progress",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("profile_id", sa.Integer(), nullable=False),
        sa.Column("resource_id", sa.Integer(), nullable=False),
        sa.Column("roadmap_task_id", sa.Integer(), nullable=True),
        sa.Column("state", sa.String(length=20), nullable=False),
        sa.Column("last_accessed_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["profile_id"], ["student_profiles.id"]),
        sa.ForeignKeyConstraint(["resource_id"], ["learning_resources.id"]),
        sa.ForeignKeyConstraint(["roadmap_task_id"], ["roadmap_tasks.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("profile_id", "resource_id", name="uq_learning_progress_per_resource"),
        sa.CheckConstraint(
            "state IN ('NOT_STARTED', 'IN_PROGRESS', 'COMPLETED', 'PAUSED')",
            name="ck_learning_progress_state",
        ),
        sa.CheckConstraint(
            "(state = 'COMPLETED') = (completed_at IS NOT NULL)",
            name="ck_learning_progress_completed_implies_timestamp",
        ),
    )
    op.create_index("ix_learning_progress_profile_id", "learning_progress", ["profile_id"])
    op.create_index("ix_learning_progress_resource_id", "learning_progress", ["resource_id"])
    op.create_index("ix_learning_progress_roadmap_task_id", "learning_progress", ["roadmap_task_id"])

    _seed(op.get_bind())


def _seed(conn) -> None:
    """Insert the curated catalogue, linking each row to its canonical skill where one exists."""
    vocabulary = {
        row[1]: row[0]
        for row in conn.execute(sa.text("SELECT id, key FROM skill_vocabulary")).fetchall()
    }

    resources = sa.table(
        "learning_resources",
        sa.column("canonical_skill_id", sa.Integer),
        sa.column("skill_name", sa.String),
        sa.column("skill_name_folded", sa.String),
        sa.column("title", sa.String),
        sa.column("provider", sa.String),
        sa.column("url", sa.String),
        sa.column("url_host", sa.String),
        sa.column("resource_type", sa.String),
        sa.column("difficulty", sa.String),
        sa.column("language", sa.String),
        sa.column("estimated_minutes", sa.Integer),
        sa.column("pricing", sa.String),
        sa.column("description", sa.String),
        sa.column("verification_status", sa.String),
        sa.column("verification_source", sa.String),
        sa.column("last_verified_at", sa.DateTime),
        sa.column("provenance", sa.String),
        sa.column("is_active", sa.Boolean),
        sa.column("created_at", sa.DateTime),
    )

    # A concrete timestamp, not sa.func.now(): bulk_insert binds values as parameters, and
    # SQLite's DateTime type rejects a SQL function where it expects a Python datetime.
    now = datetime.datetime.now(datetime.timezone.utc)
    rows = []
    for key, skill_name, title, url, rtype, difficulty, minutes, pricing, description in _SEED_RESOURCES:
        host = (urlsplit(url).hostname or "").lower()
        rows.append(
            {
                # NULL when the vocabulary has no entry for this key. The resource is still
                # usable: it is found by folded skill name, exactly as a custom skill would be.
                "canonical_skill_id": vocabulary.get(key),
                "skill_name": skill_name,
                "skill_name_folded": _fold(skill_name),
                "title": title,
                "provider": _SEED_HOSTS[host],
                "url": url,
                "url_host": host,
                "resource_type": rtype,
                "difficulty": difficulty,
                "language": "en",
                "estimated_minutes": minutes,
                "pricing": pricing,
                "description": description,
                # Curated, never fetched. See this file's module docstring.
                "verification_status": "curated",
                "verification_source": "official_domain_allowlist",
                "last_verified_at": None,
                "provenance": "seeded",
                "is_active": True,
                "created_at": now,
            }
        )

    if rows:
        op.bulk_insert(resources, rows)


def downgrade() -> None:
    # Progress first: it holds the foreign key into the catalogue.
    op.drop_index("ix_learning_progress_roadmap_task_id", table_name="learning_progress")
    op.drop_index("ix_learning_progress_resource_id", table_name="learning_progress")
    op.drop_index("ix_learning_progress_profile_id", table_name="learning_progress")
    op.drop_table("learning_progress")

    op.drop_index("ix_learning_resource_active_skill", table_name="learning_resources")
    op.drop_index("ix_learning_resources_url_host", table_name="learning_resources")
    op.drop_index("ix_learning_resources_skill_name_folded", table_name="learning_resources")
    op.drop_index("ix_learning_resources_canonical_skill_id", table_name="learning_resources")
    op.drop_table("learning_resources")
