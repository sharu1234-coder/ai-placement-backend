# TALVIORA AI — Master Completion Tracker

**The single source of truth for what is done, what is not, and what is blocked.**
Supersedes per-milestone status claims scattered across other docs. If another document
disagrees with this one, this one is newer — check its date and fix the other.

Last updated: **2026-12-28**
Covers both repositories: `ai-placement-backend` and `ai-placement-android`.

---

## How to read this

The owner's MASTER PRODUCT COMPLETION directive (§15) sets this vocabulary. A feature is
**not** complete merely because its code exists — it must be integrated and verified.

| Status | Means |
|---|---|
| **VERIFIED** | Implemented, integrated, and tested, with the result read from the tool's own exit code. |
| **IMPLEMENTED** | Code exists and is integrated, but some verification the directive asks for has not run — PostgreSQL and CI being the usual gap. Not the same as done. |
| **IN PROGRESS** | Partly landed. What is missing is named explicitly below. |
| **BLOCKED** | Cannot proceed. The blocker is named, with who can clear it. |
| **NOT STARTED** | Scoped but untouched. |

Two orthogonal facts are tracked alongside the status, because conflating them is how a
tracker starts lying:

- **MERGED** — on a development branch (`professional-presence-intelligence` /
  `career-strategy-intelligence`).
- **LOCAL** — committed to a feature branch and **not pushed**. No CI has seen it, which means
  no PostgreSQL run and no Linux Android run. A LOCAL item can be VERIFIED locally and still
  carry real unverified risk; RB-3 and RB-4 are exactly that risk.

Two rules this file exists to enforce:

1. **A number in this file was measured, not estimated.** Every count below can be
   reproduced by the command given beside it.
2. **"No production environment exists" is a status, not a footnote.** See Release Blockers.

---

## Release blockers

These stop a release regardless of how much else is DONE.

| # | Blocker | Status | Who clears it |
|---|---|---|---|
| RB-1 | **No production environment exists.** No Render account, service, database, bucket or Cron Job. No live request has ever been made. (`docs/PRODUCTION_DEPLOYMENT.md`) | **BLOCKED** | Owner — needs account creation and a real key |
| RB-2 | **No job provider is live.** `job_provider` resolves to `"none"`. Adzuna / Careerjet / Jobvetta are all unauthorised. | **BLOCKED** | Owner — paid external services |
| RB-3 | **PostgreSQL behaviour is unverified locally.** The `talviora_test` password is deliberately not stored and must not be probed for. Postgres paths are exercised in CI only. | **BLOCKED (by design)** | Owner — or accept CI as the sole evidence |
| RB-4 | **Nothing is pushed.** Three finished feature branches are local-only; no CI run and no PR exists for any M5.3 work. | **BLOCKED** | Owner — push authorisation |
| RB-5 | `warm_speech_models_on_startup` contacts huggingface.co during startup. Unreviewed for a production boot path. | **OPEN** | Engineering |

---

## Milestone status

| Milestone | Status | Evidence |
|---|---|---|
| M1–M3 | **MERGED** | Pre-dates this tracker |
| M4 Phase 3 + Final Quality Gate | **MERGED** | PR #26, merge `9f81e1a` |
| M5.0 Reconciliation & Architecture Audit | **VERIFIED** (read-only) | Defects D-1…D-7 recorded |
| M5.1 Controlled Role & Skill Curation | **MERGED** | PR #31, merge `7d022ef` |
| M5.2 Verified Learning Resources | **MERGED** | Backend PR #32/#33, Android PR #27/#28 |
| M5.2 Post-Audit Fixes | **MERGED** | Merges `5a84baa`, `154dc60` |
| M5.3-A Discovery | **VERIFIED** | 56/67 gap confirmed by service-level measurement |
| M5.3-B1 Weight version promotion | **IMPLEMENTED** · LOCAL | branch `feat/m5.3-b1-weight-version-promotion` |
| M5.3-B2 Role consolidation | **PROPOSAL ONLY — NOT APPROVED** | See below |
| M5.3-B3 Curate described roles | **IMPLEMENTED** · LOCAL | branch `feat/m5.3-b3-role-curation` (stacked on B4) |
| M5.3-B4 Technology-name aliases | **IMPLEMENTED** · LOCAL | branch `feat/m5.3-b4-technology-aliases` |
| M5.3-C Learning pathway intelligence | **IMPLEMENTED** · LOCAL | branch `feat/m5.3-c-learning-plan` + android `feat/m5.3-f-role-learning-entry` — see detail below |
| M5.3-D First-run onboarding | **IN PROGRESS** | UX landed; the async/performance half is NOT STARTED |
| M5.3-E Career execution intelligence | **NOT STARTED** | Next in line; reuses Mission + next-best-action, no new engine |
| M5.3-F Role learning reachability | **IMPLEMENTED** · LOCAL | branch `feat/m5.3-f-role-learning-entry` |
| M5.3-G Full verification | **NOT STARTED** | |

### Local branches awaiting push authorisation (RB-4)

| Repo | Branch | Contents |
|---|---|---|
| backend | `feat/m5.3-b1-weight-version-promotion` | promotion migration, coverage service, report script |
| backend | `feat/m5.3-b4-technology-aliases` | 82 technology-name aliases (stacked on B1) |
| backend | `feat/m5.3-b3-role-curation` | 25-role curation, HR alias fix, this tracker (stacked on B4) |
| backend | `feat/m5.3-c-learning-plan` | role learning plan endpoint + service (stacked on B3) |
| android | `feat/m5.3-d-onboarding-resume-step` | onboarding step indicator and constants |
| android | `feat/m5.3-f-role-learning-entry` | Profile entry into role learning, then the plan UI |

The four backend branches are **stacked, not parallel**. Alembic history is linear: two
sibling branches each claiming the same `down_revision` produce two heads and collide on merge.
Review them in order B1 → B4 → B3 → C. Only B1, B4 and B3 carry migrations; C adds none, so it
is the one that could be reordered if review needs it.

### B2 is explicitly not approved

Owner directive, 2026-12-28: *"Maintain all existing selectable roles unless a role
consolidation has been explicitly approved."*

**All 67 active roles remain selectable.** No role status, no `canonical_role_id`, and no
deprecation has been changed. The 12-role consolidation proposal stands as a proposal.
One consequence worth recording: because consolidation is off the table, the only honest
route to coverage is curation — which is what B3 does.

---

## M5.3-C — Learning intelligence (feature detail)

**Status: IMPLEMENTED · LOCAL.** Not VERIFIED, for one reason only: no CI run, so no
PostgreSQL and no Linux Android (RB-3, RB-4).

| Aspect | State |
|---|---|
| Backend | `GET /learning/roles/{role_id}/plan`, `app/services/learning_plan.py`. Composes four existing sources; adds no engine, no table, no migration, and makes no AI call. |
| Android | Role scope reads the plan instead of the flat list. Requirement groups, band pills with words, next-action card. Reachable from Profile → "See learning for this role" (M5.3-F). |
| Tests | 35 backend unit + 10 backend API + 6 Android view-model + 7 Android label. All pass; backend pytest exit 0. |
| Known limitations | Product Manager (30) is measurable but has **zero** resources — all four of its skills are soft/case-study skills the catalogue never covered. 29 roles stay deliberately uncurated. No PostgreSQL run. |
| Remaining blockers | RB-3, RB-4. Neither is engineering-clearable. |

What the directive asked for, against what exists:

| §3 requirement | State |
|---|---|
| Role-specific recommendations | Done — ordered by band, then weight, then name |
| Skill-gap analysis | Done — evidence state per requirement, from the existing engine |
| Current and target proficiency | Partly — current is the evidence state; "target" is the objective, derived from the stored `assessment_type`, not a numeric target |
| Learning objectives | Done — one per requirement, from `assessment_type`; not generated prose |
| Relevant verified resources | Done — reuses the M5.2 catalogue unchanged |
| Practical exercises / projects / assessments | **NOT STARTED** — `project_builder` and `assessment_service` exist but the plan does not yet pull from them. This is the honest remaining half of §3. |
| Progress tracking | Done — reuses `learning_progress_service` |
| Next recommended action | Done — one action, `learn` / `prove` / `none`, with its reason |
| Traceable reason for every recommendation | Done — asserted by test |
| Never show resources as available when none exist | Done — `has_resources` per requirement plus `unresourced_skills` |
| Never mark a skill complete because a resource was opened | Done, and it was already true in `record_access`; now asserted at the plan level too |

**Two bugs this work found and fixed**, both with regression tests confirmed to fail without
the fix:

1. **Alias-matched resources were attributed to the wrong requirement.** `_query_for_skills`
   keys matches by the *caller's* skill string, so the alias table correctly returns a resource
   curated as "PostgreSQL" for a requirement the role spells "Databases". Grouping those by
   `resource.skill_name` dropped every alias-matched row — the requirement read as having no
   resource while `unresourced_skills` correctly omitted it. `ResourceMatch.requirement_skill`
   now records which requirement pulled each row in.
2. **`resources_for_role(gap_skills=...)` was dead in production.** It has biased ordering
   toward beginner material since M5.2; no production caller ever passed it, only a test. The
   plan is its first real caller.

**One consolidation.** `evidenceStateDisplay` existed as three byte-identical private copies
(Career Twin, Skill Passport, Skill Passport detail), one of which noted the values "must stay
identical" while leaving a comment as the only enforcement. Folded into `ui/common`, now pinned
by a test — none of the three copies had ever been tested.

---

## Role and skill coverage — the headline metric

Reproduce with:
```
PYTHONPATH=. DATABASE_URL="sqlite:///<fresh>.db" python scripts/report_role_coverage.py
```

| Measure | M5.3-A baseline | After B1 | After B3 | Target |
|---|---|---|---|---|
| Active roles | 67 | 67 | 67 | 67 |
| **Measurable** (resolves any skill weight) | **11** | 13 | **38** | 67 |
| **Learning-ready** (weights *and* ≥1 resource) | 11 | 13 | **37** | 67 |
| Holding curation no reader sees | 13 | 0 | 0 | 0 |
| Structural integrity faults | 0 | 0 | 0 | 0 |

### The 29 roles deliberately left uncurated

Not an oversight, and not a backlog item that can be closed by writing more weights. Each
role's **defining** competency has no `skill_vocabulary` entry, so any mapping would be built
from peripheral skills only — and a readiness percentage for a role whose core is unmeasured
is progress inflation, which the evidence-integrity rules forbid.

| Group | Role IDs | Missing vocabulary |
|---|---|---|
| Core Engineering (14) | 48–61 | Embedded C/C++, microcontrollers, HDL, thermodynamics, circuit design, structural analysis. None fit the seven supported `assessment_type` values either. |
| Mobile (5) | 16–20 | Android SDK, Swift, Dart/Flutter, React Native |
| Language-specific (2) | 21, 23 | Java, C++ (`javascript` is **not** Java) |
| ML specialisms (2) | 27, 28 | NLP, Computer Vision |
| Research (2) | 74, 75 | Descriptions name no measurable competency at all |
| Business (4) | 68, 71, 72, 73 | Supply chain, technical sales, troubleshooting, documentation |

`tests/unit/test_m53_role_curation_b3.py::TestTheRefusalsHold` asserts this list stays empty,
so a later migration cannot quietly fill it with generic skills. **To clear a group:** add the
vocabulary entries first, then resources, then curate — in that order.

### Learning resource gaps

53 resources covering 39 of 54 active canonical skills. Resources must be **real, verified
URLs**; inventing them is forbidden, and `scripts/reverify_learning_resources.py` stays gated
behind `--confirm-outbound-requests` plus `--apply`.

| Gap | Detail |
|---|---|
| **Product Manager (30) has zero resources** | All four of its skills — Communication, Requirements analysis, Case studies, Data interpretation — have none. It is the only measurable role that is not learning-ready. |
| Aptitude | Weighted by 9 roles, zero resources. The single widest gap. |
| HR Recruiter (76) | 9 of 10 skills unresourced |
| Soft/case-study skills | Communication, Conflict Resolution, Interviewing Techniques, Communication & Storytelling, Case studies, Analytics case studies, Data interpretation — none resourced |
| Resourceless canonical skills | 15 of 54 |

---

## Async AI processing — investigation result (§6)

**Status: NOT STARTED (implementation). Investigation VERIFIED by grep, 2026-12-28.**

§6 asks to investigate the existing background-processing architecture *before* selecting an
implementation, and not to introduce unnecessary infrastructure. The investigation's answer is
that **almost all of the machinery already exists** and is already in production use for one
feature. Nothing needs to be invented; two endpoints need to be moved onto the existing pattern.

### What already exists

| Piece §6 asks for | Where it already is |
|---|---|
| Background execution | `fastapi.BackgroundTasks`, already used by `app/api/career_path.py` |
| Processing states | `Resume.parse_status` — `pending` / `processing` / `completed` / `failed`, already written by `resume_service.py:298` and `:374` |
| Duplicate request prevention | `app/services/idempotency.py` — `OperationClaim`, key normalisation, fingerprinting, `OperationInProgressError` |
| Progress polling target | `GET /resumes/me/latest` already returns `parse_status`; `GET /resumes/{id}/analysis` already exists |
| Client-side pending state across restart | `PendingOperationStore` (Android) — operation id, requested role, `started_at`, deadline, corruption-tolerant |
| Timeout / deadline / recovery semantics | `CareerPathGenerationLifecycle` (Android) — one final check past the deadline, and an expired outcome reported as **unconfirmed, never as a failure** |

### What is actually missing

Exactly two endpoints still do their AI work inside the request:

| Endpoint | Measured | BackgroundTasks? |
|---|---|---|
| `POST /resumes` | ~130 s | **No** (`grep -c BackgroundTasks app/api/resumes.py` → 0) |
| `POST /placement-path/generate` | ~202 s | **No** (same, 0) |

`Resume` already has the status column these would need; `PlacementPath` does not and would
need one.

### Recommended implementation — no new infrastructure

1. Move the AI work in both endpoints into `BackgroundTasks`, exactly as `career_path.py` does.
   Return 202 with the existing status field rather than blocking.
2. Add a status column to `PlacementPath` mirroring `Resume.parse_status`. Do **not** add a
   second status vocabulary.
3. Poll the existing read endpoints. Do not add a parallel "jobs" resource.
4. Reuse `idempotency.py` for duplicate-submit protection — it already raises
   `OperationInProgressError`, which is the exact case.
5. On Android, generalise `PendingOperationStore` beyond its current career-path keys and reuse
   `CareerPathGenerationLifecycle`'s rules verbatim, including "unconfirmed, never a failure".

**No queue, no broker, no worker process, no Celery, no Redis.** Those would be the
"unnecessary infrastructure" §6 names, and the single-process FastAPI deployment this project
targets does not need them for two endpoints.

**One caveat to settle before implementing.** `BackgroundTasks` runs in the same process as the
web server, so a restart mid-task loses the task. The client already tolerates exactly this —
`CareerPathGenerationLifecycle` reports an expired operation as unconfirmed rather than failed —
so the behaviour is defined, but it should be a stated product decision rather than an accident
of the implementation.

---

## Known defects

| ID | Defect | Status |
|---|---|---|
| D-1 | Two role namespaces (`roles` table vs `ROLE_FAMILIES`) | Closed by `Role.family_key` |
| D-7 | No API keys / paid services authorised | **Standing constraint, not a bug** |
| — | `"hr analyst"` aliased to the recruiting family, so a student typing "HR Analyst" got the recruiting curriculum | **FIXED** (M5.3, local) |
| — | **Role-level learning was unreachable.** The endpoint, scope, screen, route pattern, route builder, NavGraph registration and a passing route-contract test all existed — and nothing in the app ever called `learningRoleResourcesRoute`. "My Learning" advertised resources opened "from a skill, a role or a roadmap task". | **FIXED** (M5.3-F, local) |
| — | `ROLE_FAMILIES` alias sets contradict curated weights: `sde` claims "web developer", `devops_engineer` claims "cloud engineer", yet those roles share almost no weighted skills. `resolve_role_family("Frontend Developer")` still returns `sde`. | **OPEN** — affects Career Path only, not weights |
| — | Duplicate `GET /users/me` | OPEN |
| — | Resume-extracted skills are not pre-selected during onboarding | OPEN |
| — | "New" badge on nearly every drawer entry | OPEN |
| — | Roadmap / Placement Path naming collision | OPEN |
| — | Raw `Sign up failed (429)` copy | OPEN |
| — | Dev `app.db` stranded at revision `63db6bbd0fc1` (pre-M5.1) | OPEN — dev convenience only |
| — | 7 Windows-only Android DataStore test flakes (`PendingOperationStoreTest` ×3, `CareerPathGenerationLifecycleTest` ×4). Green on Linux CI. | **WON'T FIX** — environment, not product |

---

## Performance

| Path | Measured | Status |
|---|---|---|
| `POST /resumes` | ~130 s, **inside the request** | **OPEN** — needs job queue + `processing` state + client polling |
| `POST /placement-path/generate` | ~202 s, inside the request | **OPEN** — same fix |
| Local `qwen3:8b` | 30/70 CPU/GPU, frequently exceeds the 240 s timeout | Known; keep AI off live-check critical paths |

Deferred deliberately: both need a queue, a resume state machine and client polling. That is
its own batch, not a patch.

---

## Verification record

Re-run, don't trust. Always read pytest's **own** exit code — a pipe or wrapper will report
the last command's status instead.

| Suite | Command | Last result |
|---|---|---|
| Backend role/skill/learning/career regression (41 files) | `pytest <role, skill, learning, career-path, career-strategy files>` | **943 passed, 0 failed** (exit 0, 4m33s) |
| B3 curation | `pytest tests/unit/test_m53_role_curation_b3.py` | **23 passed** (exit 0) |
| B3 + role catalog re-verify | `pytest tests/unit/test_m53_role_curation_b3.py tests/unit/test_career_path_role_catalog.py` | **33 passed** (exit 0) |
| M5.3-C learning plan (unit) | `pytest tests/unit/test_m53_learning_plan.py` | **35 passed** (exit 0) |
| M5.3-C learning API | `pytest tests/api/test_learning_resources_api.py` | **53 passed** (exit 0), 10 of them new |
| M5.3-C affected-suite regression | `pytest <m52 matching, b3, role catalog, learning plan>` | **119 passed** (exit 0) |
| Backend lint | `ruff check app tests scripts` | **All checks passed** (exit 0) |
| Android unit (dev) | `gradlew.bat testDevDebugUnitTest` | **1897 tests, 7 failures** (the known flakes) |
| Android unit (prod) | `gradlew.bat testProdDebugUnitTest` | **1897 tests, 7 failures** (same) |
| Android lint + assembly | `gradlew.bat lintDevDebug assembleDevDebug assembleDevDebugAndroidTest` | **BUILD SUCCESSFUL** (exit 0) |
| Full backend suite | `pytest -q` | ~5,892 tests, **1h30m–2h20m locally** — use CI |

Android test counts come from the JUnit XML, not the Gradle exit code: `testProdDebugUnitTest`
exits 1 on the known flakes, which would otherwise mask a real failure.

The 7 failures are `PendingOperationStoreTest` (3) and `CareerPathGenerationLifecycleTest` (4) —
Windows-only, real on-disk DataStore, green on Linux CI. **Unchanged in count and identity**
across this cycle; 1884 → 1897 is exactly the 13 tests added, which is how the baseline is held
honest rather than asserted.

A count that moves by more than the tests added is a regression, not a flake. Check the identity
list, not just the total.

---

## Standing constraints

Not preferences. Violating any of these invalidates the work.

- **Never modify `master`.** Never merge. Never deploy.
- **Never push without explicit authorisation.** Never force-push, delete branches, or discard
  user changes.
- **Never weaken a test to get a green build.** No deleted assertions, no skips. When a test
  must change, conserve the count and say so.
- **Never fabricate** role mappings, learning resources, URLs, qualifications, proficiency, or
  completion. Distinguish verified / user-provided / AI-generated / inferred / missing.
- **Never introduce a second readiness percentage** or a second Career Strategy engine.
- **Never probe for the local Postgres password.**
- Treat all candidate data as private. Aggregate queries only; never export personal data.
- Backend runs on `.venv312`. The `.venv` is Python 3.9 and fails 48 tests.
- Never run Gradle and pytest at the same time (16 false `BrokenBarrier` failures).
- `local.properties` is the owner's gitignored file — never leave it modified.

---

## Next recommended action

1. **Push authorisation** for the six local branches — none has been through CI, and CI is the
   only place PostgreSQL and the Android flakes are tested honestly (clears RB-4, and is the only
   thing standing between several IMPLEMENTED items and VERIFIED).
2. **Authorise resource authoring** for Aptitude and the soft-skill cluster (Communication,
   Requirements analysis, Case studies, Data interpretation). This is the single change that
   moves learning-ready closest to measurable, and it is blocked on a human supplying real
   verified URLs — inventing them is forbidden, so no agent can clear it.
3. **M5.3-E** (career execution) on top of the now-populated weights, reusing Mission and
   next-best-action. Note that `next_best_action_service.py` currently contains **zero**
   references to learning or resources — the action engine does not know the catalogue exists,
   which is the concrete integration gap E should close.
4. **Finish §3's remaining half for M5.3-C**: exercises, projects and assessments. The plan
   composes requirements, evidence, resources and progress; it does not yet pull from
   `project_builder` or `assessment_service`, both of which already exist.
5. **Vocabulary expansion** for one deliberately-uncurated group — mobile (5 roles) is the
   best candidate, since Android/iOS/Flutter/React Native skills are assessable under the
   existing `technical` and `coding` types, unlike the Core Engineering domain skills.
6. Async AI work for the two slow endpoints, as its own batch.

**An audit lesson worth keeping.** Role-level learning passed every test it had and was
unreachable. Route-contract tests proved the builder matched the pattern; none proved anyone
called the builder. When a feature is "done but invisible", check for a caller, not a test.

**The same lesson, twice more.** `resources_for_role(gap_skills=...)` had a passing test and no
production caller. Three copies of `evidenceStateDisplay` had a comment demanding they stay
identical and no test checking that they did. Grep for callers of anything that looks finished;
a green test proves the code works, never that anything runs it.
