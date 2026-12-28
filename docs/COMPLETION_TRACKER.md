# TALVIORA AI — Master Completion Tracker

**The single source of truth for what is done, what is not, and what is blocked.**
Supersedes per-milestone status claims scattered across other docs. If another document
disagrees with this one, this one is newer — check its date and fix the other.

Last updated: **2026-12-28**
Covers both repositories: `ai-placement-backend` and `ai-placement-android`.

---

## How to read this

| Status | Means |
|---|---|
| **DONE** | Implemented, tested, and the test result was read from the tool's own exit code. |
| **MERGED** | DONE, and on a development branch (`professional-presence-intelligence` / `career-strategy-intelligence`). |
| **LOCAL** | DONE, committed to a feature branch, **not pushed**. No CI has seen it. |
| **PARTIAL** | Some of the scope landed; the rest is named explicitly below. |
| **BLOCKED** | Cannot proceed. The blocker is named, with who can clear it. |
| **NOT STARTED** | Scoped but untouched. |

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
| M5.0 Reconciliation & Architecture Audit | **DONE** (read-only) | Defects D-1…D-7 recorded |
| M5.1 Controlled Role & Skill Curation | **MERGED** | PR #31, merge `7d022ef` |
| M5.2 Verified Learning Resources | **MERGED** | Backend PR #32/#33, Android PR #27/#28 |
| M5.2 Post-Audit Fixes | **MERGED** | Merges `5a84baa`, `154dc60` |
| M5.3-A Discovery | **DONE** | 56/67 gap confirmed by service-level measurement |
| M5.3-B1 Weight version promotion | **LOCAL** | branch `feat/m5.3-b1-weight-version-promotion` |
| M5.3-B2 Role consolidation | **PROPOSAL ONLY — NOT APPROVED** | See below |
| M5.3-B3 Curate described roles | **LOCAL** | branch `feat/m5.3-b4-technology-aliases` (stacked) |
| M5.3-B4 Technology-name aliases | **LOCAL** | branch `feat/m5.3-b4-technology-aliases` |
| M5.3-C Learning pathway intelligence | **NOT STARTED** | |
| M5.3-D First-run onboarding | **PARTIAL** | UX done; performance half not started |
| M5.3-E Career execution intelligence | **NOT STARTED** | |
| M5.3-F Role learning reachability | **LOCAL** | branch `feat/m5.3-f-role-learning-entry` |
| M5.3-G Full verification | **NOT STARTED** | |

### Local branches awaiting push authorisation (RB-4)

| Repo | Branch | Contents |
|---|---|---|
| backend | `feat/m5.3-b1-weight-version-promotion` | promotion migration, coverage service, report script |
| backend | `feat/m5.3-b4-technology-aliases` | 82 technology-name aliases (stacked on B1) |
| backend | `feat/m5.3-b3-role-curation` | 25-role curation, HR alias fix, this tracker (stacked on B4) |
| android | `feat/m5.3-d-onboarding-resume-step` | onboarding step indicator and constants |
| android | `feat/m5.3-f-role-learning-entry` | Profile entry point into role learning |

The three backend branches are **stacked, not parallel**. Alembic history is linear: two
sibling branches each claiming the same `down_revision` produce two heads and collide on merge.
Review them in order B1 → B4 → B3.

### B2 is explicitly not approved

Owner directive, 2026-12-28: *"Maintain all existing selectable roles unless a role
consolidation has been explicitly approved."*

**All 67 active roles remain selectable.** No role status, no `canonical_role_id`, and no
deprecation has been changed. The 12-role consolidation proposal stands as a proposal.
One consequence worth recording: because consolidation is off the table, the only honest
route to coverage is curation — which is what B3 does.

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
| Backend lint | `ruff check app tests scripts` | **All checks passed** (exit 0) |
| Android unit (dev) | `gradlew.bat testDevDebugUnitTest` | **1884 tests, 7 failures** (the known flakes) |
| Android unit (prod) | `gradlew.bat testProdDebugUnitTest` | **1884 tests, 7 failures** (same) |
| Android lint + assembly | `gradlew.bat lintDevDebug assembleDevDebug` | **BUILD SUCCESSFUL** (exit 0) |
| Full backend suite | `pytest -q` | ~5,892 tests, **1h30m–2h20m locally** — use CI |

Android test counts come from the JUnit XML, not the Gradle exit code: `testProdDebugUnitTest`
exits 1 on the known flakes, which would otherwise mask a real failure.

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

1. **Push authorisation** for the five local branches — none has been through CI, and CI is the
   only place PostgreSQL and the Android flakes are tested honestly (clears RB-4).
2. **Authorise resource authoring** for Aptitude and the soft-skill cluster (Communication,
   Requirements analysis, Case studies, Data interpretation). This is the single change that
   moves learning-ready closest to measurable, and it is blocked on a human supplying real
   verified URLs — inventing them is forbidden, so no agent can clear it.
3. **M5.3-C/E** (pathways, career execution) on top of the now-populated weights.
4. **Vocabulary expansion** for one deliberately-uncurated group — mobile (5 roles) is the
   best candidate, since Android/iOS/Flutter/React Native skills are assessable under the
   existing `technical` and `coding` types, unlike the Core Engineering domain skills.
5. Async AI work for the two slow endpoints, as its own batch.

**An audit lesson worth keeping.** Role-level learning passed every test it had and was
unreachable. Route-contract tests proved the builder matched the pattern; none proved anyone
called the builder. When a feature is "done but invisible", check for a caller, not a test.
