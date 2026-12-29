# TALVIORA AI — Master Completion Tracker

**The single source of truth for what is done, what is not, and what is blocked.**
Supersedes per-milestone status claims scattered across other docs. If another document
disagrees with this one, this one is newer — check its date and fix the other.

Last updated: **2026-12-29**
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
  carry real unverified risk; RB-3 and RB-4 were exactly that risk until 2026-12-28.
  **No M5.3 item is LOCAL any more** — all of it was pushed, CI-verified and merged across
  2026-12-28/29. The definition is kept because it is the one that made the risk legible.
- **PR OPEN** — pushed, CI green, awaiting review and merge. CI-green is stronger evidence than
  LOCAL, and still not MERGED. **Nothing M5.3 sits here any more either**; this state was where
  all of M5.3 stood on 2026-12-28, between the pushes and the merges.

None of the three implies **deployed**. Nothing in either repository has ever been deployed —
see RB-1. A merged, CI-green development branch is the furthest any work has travelled.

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
| RB-3 | ~~PostgreSQL behaviour is unverified.~~ **CLEARED 2026-12-28 by CI.** All four M5.3 migrations ran forward, down to base and forward again on **PostgreSQL 17.12**, `alembic check` reported *"No new upgrade operations detected"*, and **1921 passed / 0 failed** against PostgreSQL. The `talviora_test` password is still deliberately not stored and still must not be probed for — CI is the evidence, as designed. | **VERIFIED (CI)** | — |
| RB-4 | ~~Nothing is pushed.~~ **CLEARED 2026-12-28**, then **re-opened and re-closed 2026-12-29.** All 13 branches were pushed and 13 PRs opened; the owner then merged 12 of them, but every PR targeted its *parent branch* and in both repos the one pointing at a development branch merged **first**, so the work flowed up into parents that had already been merged down and **neither development branch received more than the bottom feature**. Nothing was lost. Integration is now carried by exactly two PRs — backend **#41** (retargeted to `professional-presence-intelligence`, 21 commits) and Android **#34** (`career-strategy-intelligence`, 6 commits) — both green. **Both were then merged by the owner** (timestamps below are UTC; they fall on 2026-12-29 in the owner's IST day, which is the date this file uses elsewhere)**:** backend **#41** into `professional-presence-intelligence` as merge commit **`0152869`** (`01528696aa02d81a17f1dc60906967dc797faf8f`) at 20:51:12Z, and Android **#34** into `career-strategy-intelligence` as merge commit **`cdb8f96`** (`cdb8f9679f2f503d3c78dcf1e36f82f78f640bfd`) at 19:48:32Z. Post-merge CI on the development branches themselves is green — see *CI verification — 2026-12-29 (post-merge)* below. **Zero feature commits remain outside either development branch.** | **CLEARED (merged, green)** | — |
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
| M5.3-B1 Weight version promotion | **VERIFIED** · MERGED | PR #34 → dev directly, merge `8377fbe`; branch `feat/m5.3-b1-weight-version-promotion`. Post-merge CI `52383048066` |
| M5.3-B2 Role consolidation | **PROPOSAL ONLY — NOT APPROVED** | See below |
| M5.3-B3 Curate described roles | **VERIFIED** · MERGED | PR #36, integrated by #41 merge `0152869`; branch `feat/m5.3-b3-role-curation` (stacked on B4). Post-merge CI `52383048066` |
| M5.3-B4 Technology-name aliases | **VERIFIED** · MERGED | PR #35, integrated by #41 merge `0152869`; branch `feat/m5.3-b4-technology-aliases`. Post-merge CI `52383048066` |
| M5.3-C Learning pathway intelligence | **VERIFIED** · MERGED | backend PR #37 → `0152869`; android PR #30 → `cdb8f96`. Branches `feat/m5.3-c-learning-plan` + android `feat/m5.3-f-role-learning-entry` — see detail below |
| M5.3-D First-run onboarding | **VERIFIED** · MERGED | android PR #29 → dev directly, merge `bcd5d18`; the async half reached dev via `0152869`. Onboarding no longer blocks on the ~163s generation |
| M5.3-E Career execution intelligence | **VERIFIED** · MERGED | backend PR #39 → `0152869`; android PR #32 → `cdb8f96`. Branches `feat/m5.3-e-career-execution` + android `feat/m5.3-e-career-execution-ui`. No new task table and no second Career Strategy engine |
| M5.3 Async AI processing | **VERIFIED** · MERGED | backend PRs #38 + #41 → `0152869`; android PRs #31 + #33 → `cdb8f96`. Branches `feat/m5.3-async-ai-processing`, `feat/m5.3-async-placement-path` + android `feat/m5.3-async-resume-ui`, `feat/m5.3-async-placement-path-ui` — see §Async below |
| M5.3 Product Manager resource coverage | **VERIFIED** · MERGED | PR #40, integrated by #41 merge `0152869`; branch `feat/m5.3-pm-resource-coverage`. 3 of role 30's 4 skills now covered; case studies deliberately still empty |
| M5.3-F Role learning reachability | **VERIFIED** · MERGED | android PR #30, integrated by #34 merge `cdb8f96`; branch `feat/m5.3-f-role-learning-entry`. Post-merge CI `52372247275` |
| M5.3-G Full verification | **NOT STARTED** | |
| M6.4 Application identity | **VERIFIED** · MERGED (Android only) | android PR #35 → `career-strategy-intelligence`, merge `c2e0d0b`, CI `52515916122`. Identity **retained**, not migrated — see below |
| M6.8 Completion tracker correction | **VERIFIED** · MERGED | backend PR #42 → `professional-presence-intelligence`, merge `a7f269b`, post-merge CI `52556739253`. Documentation only — this file alone, no application change; branch `docs/m6.8-tracker-correction`. This row was added after #42 merged and is not part of it |

Every row above marked MERGED was checked individually, not inferred from the batch:
`git rev-list --no-merges --count <dev>..<feature-head>` returns **0** for all 14 feature
branches (8 backend, 6 Android) and each branch head is an **ancestor** of its development
branch. The feature-branch names are kept because they are how the work is found in history.
**MERGED is not deployed** — RB-1 still stands and nothing has been released.

### Pull requests — merged history and the two that carried integration

#### What happened on 2026-12-28, and why it did not integrate

Thirteen stacked PRs were pushed on owner authorisation; **each targeted its parent branch**,
and only the bottom of each stack targeted a development branch. The owner then merged 12 of
the 13. A stack merged this way integrates only if it is merged **top-down** — each child into
its parent, finishing with the bottom one into the development branch. It was not:

| Repo | Into the development branch | Into a parent branch | Order |
|---|---|---|---|
| backend | #34 at `16:22:21Z` | #35 at `17:08:38Z` | dev merge came **first** |
| android | #29 at `16:08:26Z` | #30 at `17:08:53Z` | dev merge came **first** |

So each child's work flowed *up* into a parent that had already been merged *down*. The
development branches received only `feat/m5.3-b1-weight-version-promotion` and
`feat/m5.3-d-onboarding-resume-step`; **19 backend and 5 Android feature commits were left on
branches.** No branch was deleted and every commit stayed reachable, so nothing was lost — but
nothing after the first feature was integrated either, and the individual PRs being green said
nothing about that. *A green feature branch is not an integrated feature.*

#### Resolved and verified 2026-12-29

Backend #41 was retargeted to `professional-presence-intelligence` and Android #34 opened against `career-strategy-intelligence`; the owner merged both. `git rev-list --no-merges --count <dev>..<feature-head>` now returns **0** in both repositories, and the distinctive commit of every feature branch is an ancestor of its development branch. The merge order was the reverse of the one recommended — Android at 19:48:32Z, backend at 20:51:12Z — which cost nothing because nothing is deployed; the ordering constraint is a *deployment* one and is restated, unspent, under *Next recommended action*.

#### How it was recovered, without rewriting anything

The top branch of each stack turned out to be a **superset** of everything its development
branch was missing, so one PR replaces six or five re-merges. Verified before acting, not
after: every branch's distinctive commit present on the head, `git merge-tree --write-tree`
clean against the development branch, no force-push, no branch deleted, `master` untouched.

| Repo | PR | Head | Base | Carries |
|---|---|---|---|---|
| backend | **#41** | `feat/m5.3-async-placement-path` | `professional-presence-intelligence` | **21 commits**, 41 files, +6342/−204 — the whole M5.3 backend stack |
| android | **#34** | `feat/m5.3-async-placement-path-ui` | `career-strategy-intelligence` | **6 commits** — the whole M5.3 Android stack |

#41 was **retargeted**, not recreated: its base moved from `feat/m5.3-pm-resource-coverage` to
the development branch, which turned it from the top leaf of a stack into the single merge that
lands everything. #34 is new, because all five Android PRs were already merged and none was
left open to retarget.

*Historical note.* The recommendation at the time was **merge #41 before #34** — see
*Cross-repo merge order* below for why the placement-path contract pins an order. In the event
both were merged on 2026-12-29 in the **reverse** order (Android #34 at 19:48:32Z, backend #41
at 20:51:12Z). It cost nothing, because nothing is deployed and no device was ever talking to a
backend. The reasoning is preserved rather than deleted because the constraint itself did not
expire: it survives as a **deployment** constraint, restated unspent under *Next recommended
action*.

#### Merged on 2026-12-28 (all by the owner, `autoMerge=none`)

| Repo | PR | Head | Merged into |
|---|---|---|---|
| backend | #34 | `feat/m5.3-b1-weight-version-promotion` | `professional-presence-intelligence` (`8377fbe`) |
| backend | #35 | `feat/m5.3-b4-technology-aliases` | `feat/m5.3-b1-weight-version-promotion` (`99ef9da`) |
| backend | #36 | `feat/m5.3-b3-role-curation` | `feat/m5.3-b4-technology-aliases` (`22b8aa7`) |
| backend | #37 | `feat/m5.3-c-learning-plan` | `feat/m5.3-b3-role-curation` (`058e45a`) |
| backend | #38 | `feat/m5.3-async-ai-processing` | `feat/m5.3-c-learning-plan` (`a724687`) |
| backend | #39 | `feat/m5.3-e-career-execution` | `feat/m5.3-async-ai-processing` (`26df315`) |
| backend | #40 | `feat/m5.3-pm-resource-coverage` | `feat/m5.3-e-career-execution` (`2bdb088`) |
| android | #29 | `feat/m5.3-d-onboarding-resume-step` | `career-strategy-intelligence` (`bcd5d18`) |
| android | #30 | `feat/m5.3-f-role-learning-entry` | `feat/m5.3-d-onboarding-resume-step` (`c241544`) |
| android | #31 | `feat/m5.3-async-resume-ui` | `feat/m5.3-f-role-learning-entry` (`a17093f`) |
| android | #32 | `feat/m5.3-e-career-execution-ui` | `feat/m5.3-async-resume-ui` (`c547208`) |
| android | #33 | `feat/m5.3-async-placement-path-ui` | `feat/m5.3-e-career-execution-ui` (`86033f3`) |

Eleven of those twelve merged into a *feature* branch, which is why the merge count and the
integration state disagree so completely.

#### What the two integration PRs contained

| Work | Where it came from | What it does |
|---|---|---|
| B1 | #34 — **already in the development branch** | promotion migration, coverage service, report script |
| B4 | #35, now in #41 | 82 technology-name aliases |
| B3 | #36, now in #41 | 25-role curation, HR alias fix, this tracker |
| C | #37, now in #41 | role learning plan endpoint + service |
| async-ai | #38, now in #41 | resume parse deferred, `async_operations`, `GET /resumes/{id}/status` |
| E | #39, now in #41 | next-best-action resources + learning-plan projects/blueprints |
| pm-resources | #40, now in #41 | Atlassian/Google/Khan resources for Product Manager, allowlist entry, migration `e9b4c2d75a13` |
| async-placement-path | #41 | `POST /placement-path/generate` deferred, `GET /placement-path/status` |
| **D-15 fix** | #41 (`cae5919`, new 2026-12-29) | the duplicate-generation race, fixed in the shared engine |
| **boundary test** | #41 (`fe7a60a`, new 2026-12-29) | AI-call boundary asserted on intervals, not durations |
| D | #29 — **already in the development branch** | onboarding step indicator and constants |
| F | #30, now in #34 (android) | Profile entry into role learning, then the plan UI |
| async-resume-ui | #31, now in #34 | four-state upload flow + parse polling |
| E-ui | #32, now in #34 | NBA resource button, plan projects, practice note |
| async-placement-path-ui | #33, now in #34 | generation polling, restart recovery, the unbounded-loop fix |
| **wire contract** | #34 (`2dec331`, new 2026-12-29) | the generation DTO contract pinned, including the shape it must refuse |

#### Cross-repo merge order — checked, not assumed

The two async changes are **not** equally version-tolerant, and the difference decides the order.

| Pair | Safe app-first? | Why |
|---|---|---|
| Android #34 ↔ backend #41 (resume part) | **Yes, either order** | The response body is field-identical on both sides (`{id, parse_status, analysis?}`); only the status code and the *value* of `parse_status` changed. The app polls **only** when told `processing` (`ResumeUploadViewModel.kt:145`), so against the older backend it reads the finished analysis straight out of the upload reply and never calls `/status`. |
| Android #34 ↔ backend #41 (placement path) | **No — breaks** | The dev branch returns `201 PlacementPathRead`; the app expects `PlacementPathGenerationStatusDto {state, detail, path_id?}` with `state` and `detail` **non-nullable, no defaults**. Merging the app first throws `MissingFieldException` on every Generate tap, during deserialization, before any branching. |

**This corrects an earlier claim in PR #31's own description**, which said merging it before the
backend would leave the app polling a missing endpoint. It would not. The lesson is the
distinction itself: *changing a status code is compatible; replacing the response body is not.*
The resume change kept its body and survives either order; the placement-path change replaced
its body and pins the order. Worth asking of every future async conversion.

The backend branches are **stacked, not parallel**. Alembic history is linear: two sibling
branches each claiming the same `down_revision` produce two heads and collide on merge.
Review them in order **B1 → B4 → B3 → C → async-ai → E → pm-resource-coverage →
async-placement-path**. Only B1, B4, B3 and pm-resource-coverage carry migrations; C,
async-ai, E and async-placement-path add none. `alembic heads` reports a single head,
`e9b4c2d75a13`.

The Android branches are likewise stacked: **D and F are independent of each other**, then
F → async-resume-ui → E-ui → async-placement-path-ui.

### B2 is explicitly not approved

Owner directive, 2026-12-28: *"Maintain all existing selectable roles unless a role
consolidation has been explicitly approved."*

**All 67 active roles remain selectable.** No role status, no `canonical_role_id`, and no
deprecation has been changed. The 12-role consolidation proposal stands as a proposal.
One consequence worth recording: because consolidation is off the table, the only honest
route to coverage is curation — which is what B3 does.

---

## M5.3-C — Learning intelligence (feature detail)

**Status: VERIFIED · MERGED.** Backend PR #37 reached `professional-presence-intelligence`
inside #41 (merge `0152869`); Android PR #30 reached `career-strategy-intelligence` inside #34
(merge `cdb8f96`). The reason it was not VERIFIED — no CI run, so no PostgreSQL and no Linux
Android — stopped holding on 2026-12-28, and post-merge CI on the development branches
themselves (`52383048066`, `52372247275`) is green. Nothing here awaits review or merge.
**Not deployed** — see RB-1.

| Aspect | State |
|---|---|
| Backend | `GET /learning/roles/{role_id}/plan`, `app/services/learning_plan.py`. Composes four existing sources; adds no engine, no table, no migration, and makes no AI call. |
| Android | Role scope reads the plan instead of the flat list. Requirement groups, band pills with words, next-action card. Reachable from Profile → "See learning for this role" (M5.3-F). |
| Tests | 35 backend unit + 10 backend API + 6 Android view-model + 7 Android label. All pass; backend pytest exit 0. |
| Known limitations | Product Manager (30) had **zero** resources; three of its four skills are now covered (#40), `case_studies` deliberately still empty. 29 roles stay deliberately uncurated. |
| Remaining blockers | None. Merged and CI-verified. What stands between this and a student is RB-1 (no production environment), which engineering cannot clear. |

What the directive asked for, against what exists:

| §3 requirement | State |
|---|---|
| Role-specific recommendations | Done — ordered by band, then weight, then name |
| Skill-gap analysis | Done — evidence state per requirement, from the existing engine |
| Current and target proficiency | Partly — current is the evidence state; "target" is the objective, derived from the stored `assessment_type`, not a numeric target |
| Learning objectives | Done — one per requirement, from `assessment_type`; not generated prose |
| Relevant verified resources | Done — reuses the M5.2 catalogue unchanged |
| Practical exercises / projects / assessments | **IMPLEMENTED** (M5.3-E, 2026-12-28) — `PlanRequirement` now carries `projects` and `practice_blueprint_id`, read from the student's own primary `CareerPath`. No new table: `CareerPathSkillItem.practice_blueprint_id` and `CareerPathProject.skills_demonstrated` already linked skills to assessments and projects. Rendered as a PROVE IT section per requirement. |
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

58 resources covering 42 of 54 active canonical skills (53 / 39 before 2026-12-28). Resources
must be **real, verified URLs**; inventing them is forbidden, and
`scripts/reverify_learning_resources.py` stays gated behind `--confirm-outbound-requests` plus
`--apply`. It has **not** been run: every row in the catalogue is `verification_status='curated'`
with `last_verified_at` NULL, which means a reviewer checked the publisher and the URL's shape
offline and nobody opened the page.

| Gap | Detail |
|---|---|
| ~~**Product Manager (30) has zero resources**~~ | **Closed for 3 of 4 skills** (migration `e9b4c2d75a13`, 2026-12-28). Requirements analysis → Atlassian's PRD and user-stories guides. Communication → Google's Technical Writing One and course overview. Data interpretation → the Khan Academy statistics course this catalogue already lists under Statistics, reused rather than a new URL invented. |
| **Case studies — still empty, deliberately** | Searched; nothing met the bar. Every candidate was a paid or freemium interview-prep vendor (Exponent, Product School, Leland, CaseBasix) or a consultancy blog, against a catalogue whose other 57 rows are free first-party publishers. MIT OpenCourseWare's case-based courses are archived 2004–2014 economics and operations material, not product cases. The API's honest empty state is the better answer, and the UI already says it in those words. |
| Aptitude | Weighted by 9 roles, zero resources. The single widest gap. **Out of scope** for the Product Manager work and nothing was searched for it. |
| HR Recruiter (76) | 9 of 10 skills unresourced |
| Analytics case studies | Still unresourced. Same reasoning as Case studies; also out of scope and unsearched. |
| Other soft skills | Conflict Resolution, Interviewing Techniques, Communication & Storytelling — still unresourced |
| Resourceless canonical skills | 12 of 54 |

One reviewed change to a security-adjacent list came with this: **`www.atlassian.com` was added
to `HOST_ALLOWLIST`** in `app/services/resource_verification.py`. That module's own rule is that
adding a publisher is a reviewed change rather than a data entry, so it is flagged here for
review: it meets the same bar as the vendor-authored hosts already on the list
(`www.cloudflare.com`, `www.nngroup.com`), is free to read and has stable URLs.
`developers.google.com` and `www.khanacademy.org` were already allowlisted.

---

## Async AI processing (§6) — built

**Status: VERIFIED · MERGED.** Implemented 2026-12-28; CI-verified and merged 2026-12-29. The
backend half reached `professional-presence-intelligence` via PRs #38 and #41 (merge
`0152869`); the Android half reached `career-strategy-intelligence` via PRs #31 and #33 (merge
`cdb8f96`). This section previously read *"Not VERIFIED: no CI run, therefore no PostgreSQL run,
and no Linux Android run"* — true when written, and superseded by the CI sections below, where
both PostgreSQL 17 and a booted API 36 emulator ran. **Not deployed** (RB-1). The local figures
under *Local verification* are kept as the pre-CI record, not as the current evidence;
everything there was measured locally, with every pytest exit code read from the log rather
than from a shell wrapper.

Both endpoints §6 names now return **202** and do their AI work after the response:

| Endpoint | Was | Now | Status read from |
|---|---|---|---|
| `POST /resumes` | 201 after a 98–183 s parse | 202, parse deferred | `GET /resumes/{id}/status` |
| `POST /placement-path/generate` | 201 after a ~163 s generation | 202, generation deferred | `GET /placement-path/status` |

### The durability question, answered rather than avoided

§6 says not to pretend `BackgroundTasks` is durable across process crashes. It is not, and
nothing here claims otherwise. The decision is recorded in full in the module docstring of
`app/services/async_operations.py`; the short form:

* A durable job system answers *"how does this work resume after the process dies?"*
* These two operations do not need that answer, because **the state is already durable**
  (`OperationClaim` is a row with a `UNIQUE (profile_id, idempotency_key)` constraint), the
  **executor does not need to be** (`CLAIM_TIMEOUT` already defines the dead-worker case), there
  is **nothing to resume** (no durable partial effects — a dead parse leaves a `Resume` row at
  `processing`, a dead generation leaves no path at all), and the person who wants the answer is
  **holding the phone** and can press the button again.
* A queue would buy automatic resumption after a crash, at the cost of a broker, a worker
  deployment, a second thing to monitor and a new class of failure — in a product that has no
  production environment at all yet (RB-1).

**No Redis, no Celery, no broker, no worker process, no new task table.** If that trade ever
stops holding — many operations, or one whose partial effects are expensive to redo — the honest
fix is a durable queue, not a bigger version of this. The docstring says so, so that the next
person changing it knows it was a decision.

### What a crash looks like to the student

`unconfirmed`, never `failed`. A claim still in `claimed` past `idempotency.CLAIM_TIMEOUT`
(15 minutes) reads as `unconfirmed` — derived at read time and **never written back**, so the
read path stays read-only. Both clients say "we lost track of this", not "it broke", because the
server genuinely does not know which happened. An `unconfirmed` operation names no result id:
a claim that never settled has nothing it can vouch for.

### Two corrections to this tracker's own earlier recommendation

The investigation section this replaces got two things wrong, recorded here rather than quietly
overwritten:

1. *"Add a status column to `PlacementPath` mirroring `Resume.parse_status`."* **Not possible.**
   `PlacementPath.status` is `active`/`superseded` under the partial unique index
   `uq_placement_path_one_active_per_profile`, so there is no room in that column for "being
   built", and a second status column would have been the second status vocabulary the same
   recommendation forbade. The generation's state lives on the `OperationClaim` row instead —
   which needed no migration at all.
2. *"Generalise `PendingOperationStore` beyond its career-path keys."* **Not needed for either
   endpoint.** The server already holds the durable row, and both clients recover by asking the
   server. Career path needed a local record only because generating one *replaces* the current
   path; a resume parse and a placement-path generation are both recoverable from a status read.

### What stayed synchronous, deliberately

Validation the student needs an answer to. `POST /placement-path/generate` still answers 422 on
the request for "no analysed resume" and "no placement-relevant skills" — `build_generation_specs`
runs before the claim is taken. Deferring those would turn an actionable sentence into a
four-minute wait ending in a generic failure. A side benefit the concurrency suite now asserts:
because validation runs *before* the claim, a refused request leaves no claim behind at all, so
the student's next (correct) attempt under the same key cannot be answered 409 for a request that
never ran.

### Local verification

| Run | Result |
|---|---|
| `tests/unit/test_m53_async_operations.py` | 23 passed |
| `tests/api/test_m53_async_resume.py` | 15 passed |
| `tests/api/test_m53_async_placement_path.py` | 17 passed |
| `tests/api/test_placement_path.py` | 23 passed |
| `tests/api/test_placement_path_concurrency.py` + `test_business_claim.py` | 40 passed — including the ten-way race, one model call, one active path |
| `tests/api/test_ai_output_leak_parity.py` | 32 passed |
| Android `testDevDebugUnitTest` / `testProdDebugUnitTest` | 1916 tests, 7 failed — the 7 known Windows-only flakes, unchanged |
| Android, the six classes this touched | 60 passed, 0 failed — run on their own first, after the loop above, to get the answer in 50s rather than 7m |

### What is NOT covered

* **No wall-clock proof that the request returns early.** Starlette's `TestClient` runs
  background tasks before the request returns, so every test here observes the deferred work as
  already finished. That the response is *composed* without the result is assertable and is
  asserted; that it is *sent* earlier is a property of the ASGI server. Measuring it with a
  stopwatch against an inline task would be theatre.
* ~~No PostgreSQL run (RB-3) and no CI run (RB-4).~~ **Both covered on 2026-12-28** — see
  *CI verification* below.
* ~~No emulator run.~~ **Covered on 2026-12-28.** Android CI has an `instrumentation` job that
  enables KVM, installs the API 36 system image, creates and boots an AVD, and runs
  `connectedDevDebugAndroidTest`. It passed on all five Android PRs. The earlier note was
  written from the local build, where only `compileDevDebugAndroidTestKotlin` ran; it was wrong
  about CI, which does execute them.
* **Still not covered: a real device.** The emulator is not a phone. Nobody has watched a real
  three-minute generation on real hardware, and the battery and thermal behaviour of the
  polling loops is still unobserved.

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
| **D-15** | **A concurrent duplicate that arrives just after the winner settles bought a second generation.** `run_business_once` decided "concurrent duplicate" vs "new deliberate request" from `waited` alone — whether *this* request ever saw the claim in flight — and the module's own note said outright that *"a request that finds the claim already settled never overlapped anything"*. It can have: a duplicate whose first read lands microseconds **after** the winner's settle observes nothing to wait for, yet it was inside the engine the whole time, holding a request claim minted before the settle. Under `on_settled=REGENERATE` it fell to the final `else`, `_reclaim`ed and **ran the model again** — ~163 seconds of inference for one tap of Generate. **The async move is what made it reachable:** generation used to run inside the request, holding the claim `claimed` for the full ~163s so every straggler saw it in flight; deferred, `claimed → succeeded` can finish in milliseconds. | **FIXED 2026-12-29** (`cae5919`, backend #41). **Reproduced deterministically before being fixed** — the CI failure was intermittent (2 of 4 SQLite runs, never on PostgreSQL), which is the profile of a test that reaches the branch by luck, so `ClaimReadGate` now holds the duplicate's first claim read until the owner has settled and the ordering is enforced rather than hoped for. It fails reliably without the fix. **The fix compares instants, not a window:** a claim whose `completed_at` is at or after this request's `started_at` was still running when the request arrived. No duration to tune, no new state (`settle` already writes `completed_at`), no new lock, and the Phase 19 AI-call boundary untouched. `waited` stays — it is still the only proof of overlap with a generation that has **not** settled. Verified: 91 idempotency tests, 83 concurrency/async tests, the placement-path concurrency suite 5×, and **1922 passed / 0 failed on PostgreSQL 17** in run `52363820321` (the new test is in the `test-postgres` selection; the count rose by exactly +1). `test_a_request_arriving_after_settlement_regenerates` — the opposite behaviour a careless fix breaks — still passes. Not skipped, xfailed, weakened or deleted. |
| — | **The roadmap screen looped without end when a generation was reported finished with no path to show.** `load()` asked `resumeOrOfferGeneration()` whenever there was no current path; that asked `load()` back whenever the status said `completed`. Each turn launched a coroutine instead of recursing, so no `StackOverflowError` ended it and nothing in it ever waited — a hot phone and a flat battery behind a screen that looks like it is loading. | **FIXED** (M5.3, local) — introduced and found in this cycle |
| — | **The AI-call boundary test asserted a duration where it meant an overlap.** `test_no_transaction_outlives_the_ai_call_it_used_to_contain` ended with `assert longest < delay_ms` — if nothing spans a 400ms call, nothing should last 400ms either. That inference holds one way only: it asked whether any transaction was *as long as* the call when the invariant is whether any transaction *overlapped* it, and on a loaded runner a write phase running entirely **after** the call can outlast it without touching the boundary. CI reported `assert 415.3 < 400.0` on a commit whose only change from two green runs was a line of documentation, with `probe.open_at_ai` **empty in that same run** — the invariant held and the proxy failed. | **FIXED 2026-12-29** (`fe7a60a`, backend #41). The threshold is **gone, not raised**: the probe records endpoints and the test asserts that no transaction interval intersects an AI call window. Strictly stronger — anything that genuinely contained a call must overlap it — plus a non-vacuity guard so the test cannot pass by the provider never being called. Locally the same figure is 14.3ms. |
| — | 7 Windows-only Android DataStore test flakes (`PendingOperationStoreTest` ×3, `CareerPathGenerationLifecycleTest` ×4). Green on Linux CI. | **WON'T FIX** — environment, not product |

---

## Performance

| Path | Measured | Status |
|---|---|---|
| `POST /resumes` | ~130 s of parse work, **formerly inside the request** | **CLOSED 2026-12-29** — returns `202`, parse deferred, polled via `GET /resumes/{id}/status` (`app/api/resumes.py:85` and `:229`). Merged in `0152869` |
| `POST /placement-path/generate` | ~202 s of generation work, formerly inside the request | **CLOSED 2026-12-29** — returns `202`, generation deferred, polled via `GET /placement-path/status` (`app/api/placement_path.py:31` and `:117`). Merged in `0152869` |
| Local `qwen3:8b` | 30/70 CPU/GPU, frequently exceeds the 240 s timeout | Known; keep AI off live-check critical paths |

**What "closed" claims, and what it does not.** The AI work no longer runs inside the request,
and the response is composed without its result — asserted by test, with the `202` and the
status endpoint both present in the merged code at the lines cited. It does **not** claim a
measured wall-clock improvement. As *What is NOT covered* records above, Starlette's
`TestClient` runs background tasks before the request returns, so no test here observes an early
send, and there is no production environment to measure one in (RB-1). The model did not get
faster; it stopped being in the caller's way.

**Still deliberately deferred — and not the same item.** The earlier note here said both paths
"need a queue, a resume state machine and client polling. That is its own batch, not a patch."
The state machine and the polling *were* that batch and they shipped. The **queue** was examined
and deliberately not built — see *The durability question, answered rather than avoided* above.
That stays a genuine future item rather than a closed one: if these operations ever multiply, or
one acquires partial effects that are expensive to redo, the honest fix is a durable queue and
not a larger version of `BackgroundTasks`.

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
| Async operations (unit) | `pytest tests/unit/test_m53_async_operations.py` | **23 passed** (exit 0) |
| Async resume upload | `pytest tests/api/test_m53_async_resume.py` | **15 passed** (exit 0) |
| Async placement path | `pytest tests/api/test_m53_async_placement_path.py` | **17 passed** (exit 0) |
| Placement path + concurrency | `pytest tests/api/test_placement_path{,_concurrency}.py tests/unit/test_business_claim.py` | **63 passed** (exit 0) — ten-way race still one model call, one active path |
| AI output leak parity | `pytest tests/api/test_ai_output_leak_parity.py` | **32 passed** (exit 0) |
| M5.3-E career execution | `pytest tests/unit/test_next_best_action_service.py tests/unit/test_m53_learning_plan.py` | **81 passed** (exit 0) — 36 + 45 |
| PM resources + catalogue migration | `pytest tests/unit/test_m53_pm_resources_migration.py tests/unit/test_m52_catalogue_migration.py` | **38 passed** (exit 0) — 13 new, and M5.2's own decision test still green |
| Resource verification sweep | `pytest tests/unit -k "verification or allowlist or catalogue or resource"` | **155 passed** (exit 0) |
| Both workstreams, broad regression (29 suites) | `pytest <async, placement path, claim, learning, career, resource, migration suites>` | **761 passed, 0 failed** (exit 0, 7m09s) |
| Backend lint | `ruff check app tests scripts` | **All checks passed** (exit 0) |
| Android unit (dev) — 2026-12-28 cycle | `gradlew.bat testDevDebugUnitTest` | **1916 tests, 7 failures** (the known flakes) |
| Android unit (prod) — 2026-12-28 cycle | `gradlew.bat testProdDebugUnitTest` | **1916 tests, 7 failures** (same) |
| Android unit, both flavors — 2026-12-29 cycle | the same two tasks, with `--continue` | **1921 tests, 7 failures** in each flavor — the same 7 names; the +5 is `PlacementPathGenerationWireTest` |
| Android lint + assembly | `gradlew.bat lintDevDebug assembleDevDebug assembleDevDebugAndroidTest` | **all ran** — `GRADLE EXIT: 1` from the two test tasks' known flakes, read from the log; `compileDevDebugAndroidTestKotlin` executed |
| Full backend suite (M5.3 pre-integration cycle, local) | `pytest -q` | ~5,892 tests, **1h30m–2h20m locally** — use CI. The integrated figure is larger and is CI's, not this one: **6,120 passed + 64 skipped = 6,184 collected** in run `52383048066` on `professional-presence-intelligence`. Do not read the two as the same measurement — different cycle, different branch, different runner. |

Android test counts come from the JUnit XML, not the Gradle exit code: `testProdDebugUnitTest`
exits 1 on the known flakes, which would otherwise mask a real failure.

The 7 failures are `PendingOperationStoreTest` (3) and `CareerPathGenerationLifecycleTest` (4) —
Windows-only, real on-disk DataStore, green on Linux CI. **Unchanged in count and identity**
across every cycle so far; 1884 → 1897 → 1910 → 1916 → 1921 is exactly the tests added each
time, which is how the baseline is held honest rather than asserted.

A count that moves by more than the tests added is a regression, not a flake. Check the identity
list, not just the total.

### CI verification — 2026-12-28, the first CI evidence for any M5.3 work

Thirteen PRs, thirteen CI runs. **Everything that was "unverified by design" is now verified.**

| Check | Where | Result |
|---|---|---|
| **M5.3 migrations on PostgreSQL** | backend `test-postgres`, all 8 PRs | **success on all 8.** `b7c2f9e41d83` → `c8e3a05b16f4` → `d4f6a92b7c18` → `e9b4c2d75a13` ran forward, **all the way down to base** (66 downgrade steps), then **forward again**. Reversibility proven, not asserted. |
| `alembic check` | backend `test-postgres` | **"No new upgrade operations detected."** Models and migrations agree — no drift. |
| **PostgreSQL integration + concurrency** | `pytest tests/api tests/unit/test_business_claim.py tests/unit/test_job_application_reminder_concurrency.py` | **1921 passed, 2 skipped, 0 failed** (30m35s) on **PostgreSQL 17.12**. The claim-concurrency tests had never run against a real row-locking database anywhere before this. |
| Backend SQLite suite | backend `test` | **6119 passed, 64 skipped, 0 failed** (34m39s) |
| Backend lint + audit | backend `test` | `ruff`: **All checks passed**; `pip-audit`: **No known vulnerabilities found** |
| Android unit, both flavors | android `build` | **BUILD SUCCESSFUL** — and **the 7 Windows flakes did not fail on Linux**, confirming they are environment-specific. They were preserved in the code, not weakened, skipped or deleted. |
| **Android instrumentation on an emulator** | android `instrumentation` | **BUILD SUCCESSFUL in 9m33s** — `connectedDevDebugAndroidTest` on a booted API 36 AVD, all 5 PRs |
| Android lint, APKs, R8, bundle | android `build` | lint, both debug APKs, release APK (R8/shrinking) and `.aab` all **successful** |

**One run came back `cancelled`, not failed** (backend `feat/m5.3-b4-technology-aliases`, run
`52329766866`). Investigated rather than counted: the workflow sets
`concurrency: cancel-in-progress: true`, and merging #34 into that PR's base recomputed its
merge ref and fired a newer run at the same second, which superseded it. Its **`test-postgres`
job had already succeeded**; only the SQLite job was cut short.

**Re-run `52335820223` came back fully green** — `test-postgres` **1881 passed, 2 skipped, 0
failed** (27m19s) with `alembic check` clean, and `test` **5987 passed, 64 skipped, 0 failed**
(23m08s), `ruff` and `pip-audit` clean. The counts sit below the top-of-stack figures because
this branch is earlier in the stack and carries fewer of the cycle's new tests — which is the
expected shape, not a shortfall.

**So: 13 branches, 13 green runs.** *A cancelled run is not a green run — it is a missing
result, and it gets chased until it is one.*

**What those 13 runs did and did not prove.** Each tested a branch against **its own parent**,
which is what a stacked PR's merge ref is. None of them tested the whole stack against a
development branch, because no PR pointed at one above the bottom of the stack. They were
honest evidence about features and silent about integration — which is exactly the gap the
2026-12-28 merges then fell into. *A green feature branch is not an integrated feature.*

### CI verification — 2026-12-29, the first evidence for the **integrated** stack

Run `52363820321` (backend #41) is the first CI run of all 21 M5.3 backend commits merged
against `professional-presence-intelligence`, and run `52364200528` (Android #34) the first of
all 6 Android commits against `career-strategy-intelligence`. Both **green**.

| Check | Where | Result |
|---|---|---|
| Backend SQLite suite | `52363820321` → `test` | **6120 passed, 64 skipped, 0 failed** (31m19s) |
| **PostgreSQL integration + concurrency** | `52363820321` → `test-postgres` | **1922 passed, 2 skipped, 0 failed** (36m27s) on **PostgreSQL 17** |
| **M5.3 migrations on PostgreSQL** | `52363820321` → `test-postgres` | forward, **down to base**, forward again — again, on the integrated stack |
| `alembic check` | `52363820321` → `test-postgres` | **"No new upgrade operations detected."** |
| Backend lint + security audit | `52363820321` → `test` | `ruff`: **All checks passed**; `pip-audit`: **No known vulnerabilities found** |
| **The D-15 regression test on PostgreSQL** | `52363820321` → `test-postgres` | counts rose **6119 → 6120** and **1921 → 1922**, exactly +1 in each — the one test added. `test_business_claim.py` is in the PostgreSQL selection, so the race fix is verified against a real row-locking database, not only SQLite. |
| Android unit tests, both flavors | `52364200528` → `build` | **BUILD SUCCESSFUL** — `testDevDebugUnitTest`, `testProdDebugUnitTest` and `lintDevDebug` all ran |
| **Android instrumentation on an emulator** | `52364200528` → `instrumentation` | **BUILD SUCCESSFUL** — `connectedDevDebugAndroidTest` on a booted API 36 AVD |
| **The 7 Windows flakes on Linux** | `52364200528` | **zero failures.** Preserved in the code, unweakened. |

**Local Android, for completeness** (2026-12-29): `testDevDebugUnitTest` **1921 tests / 7
failures**, `testProdDebugUnitTest` **1921 tests / 7 failures** — the same 7 names in each
flavor, the known Windows-only set, and nothing else. `PlacementPathGenerationWireTest`: **5
tests, 0 failures in both flavors.** Read from the JUnit XML rather than from Gradle's exit
code, which is 1 purely because of those 7. *Gradle stops the task graph on first failure, so
the first pass never ran the prod flavor or lint at all — `--continue` is what made that
evidence exist rather than be assumed.*

### CI verification — 2026-12-29 (post-merge), the development branches themselves

The runs above tested the *pull requests*. These are the first runs of the development branches
themselves once the M5.3 merges landed, and they are the only evidence that integration actually
happened rather than that two diffs were once green. **The Android development branch has since
moved past this run** — see *M6.4* below.

| Check | Where | Result |
|---|---|---|
| Backend SQLite suite | `52383048066` -> `test` | **6120 passed, 64 skipped, 0 failed** (24m05s) |
| **PostgreSQL integration + concurrency** | `52383048066` -> `test-postgres` | **1922 passed, 2 skipped, 0 failed** (36m14s) |
| **Migrations on PostgreSQL** | `52383048066` -> `test-postgres` | forward, down to base, forward again |
| `alembic check` | `52383048066` -> `test-postgres` | **"No new upgrade operations detected."** |
| Backend lint + security audit | `52383048066` -> `test` | `ruff`: **All checks passed**; `pip-audit`: **No known vulnerabilities found** |
| Android unit tests, both flavors | `52372247275` -> `build` | **success** -- `testDevDebugUnitTest`, `testProdDebugUnitTest`, `lintDevDebug`, `compileDevDebugAndroidTestKotlin` and `bundleProdRelease` all executed |
| **Android instrumentation on an emulator** | `52372247275` -> `instrumentation` | **success** -- `connectedDevDebugAndroidTest` |
| **The 7 Windows flakes on Linux** | `52372247275` | **zero failures.** Preserved in the code, unweakened. |

Counts are identical to the pre-merge runs, which is what a correct merge of an already-green
diff should produce. Verified by content as well as by commit count: `_overlapped` is present at
`app/services/idempotency.py:635` with the corrected predicate at `:732`; `ClaimReadGate` and the
D-15 regression test are both in `tests/unit/test_business_claim.py`; the boundary test asserts
on intervals, with the former `longest < delay_ms` line surviving only as a comment explaining
what replaced it; and all 5 `PlacementPathGenerationWireTest` cases are on the Android
development branch.

### M6.4 — Android application identity (2026-12-29, after the M5.3 merges)

Android PR **#35** merged into `career-strategy-intelligence` at **12:00:03Z** as merge commit
**`c2e0d0b`** (`c2e0d0b0bd306b440c5ecd780dbb8fe32b684b99`), now that branch's head. The push
fired run **`52515916122`**: `build` **success**, `instrumentation` **success**.

This is an identity **correction, not a migration**. An earlier plan to move to
`com.talviora.ai` behind new Firebase projects was abandoned and reversed *before* the merge, so
the final state keeps what already existed:

| Setting | Final value |
|---|---|
| Production `applicationId` | `com.aiplacementos.app` |
| Development `applicationId` | `com.aiplacementos.app.dev` (via `applicationIdSuffix`) |
| Kotlin `namespace` | `com.aiplacementos.app` |
| Firebase project | `ai-placement-os` — existing, both Android apps already registered in it |
| Deep-link scheme | `aiplacementos://presence`, GitHub OAuth callback preserved |

No Firebase project was created and no duplicate Android registration was added. The merged diff
is **one file — `README.md`, +93/−9** — documentation only: the TALVIORA AI rebrand covers the
product name, not the package names or the Firebase registrations.

Two records worth keeping straight. The PR **title** still reads *"migrate TALVIORA AI
application identity"*, which is not what the final change does; it is wrong in the merge commit
subject and cannot now be edited there. And **the app is not published** — no Play Console
track, no release, and the upload keystore plus its four signing secrets are still unset. Play
Console is the only authority on whether `com.aiplacementos.app` is reserved, and nobody has
checked it.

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

1. ~~Push authorisation.~~ ~~Review and merge the two stacks bottom-up.~~ ~~Merge backend
   #41, then Android #34.~~ **Done and verified 2026-12-29.** Both PRs are merged
   (`0152869`, `cdb8f96`), post-merge CI on both development branches is green, and no M5.3
   commit remains outside a development branch. `master` was not touched and still reads
   `a8c43e3` (backend) / `33403ee` (Android). **One ordering constraint survives this item and
   is NOT spent:** the app's `PlacementPathGenerationStatusDto` cannot decode the old
   synchronous `201 PlacementPathRead` body, so whenever a backend is actually deployed it must
   carry the async `202` contract *before* an app build containing that DTO reaches a device.
   Merging Android first did not spend it only because nothing is deployed. It is a deployment
   constraint, not a merge one, and `PlacementPathGenerationWireTest` now fails if the old
   shape returns.
2. **Review the `HOST_ALLOWLIST` addition** (`www.atlassian.com`). That module's own rule makes
   adding a publisher a reviewed change, and this one was made by an agent.
3. **Authorise resource authoring** for Aptitude (9 roles, zero resources — the widest remaining
   gap) and for the case-study cluster. Case studies was searched and deliberately left empty:
   nothing free and first-party exists at this catalogue's bar, so clearing it needs a human
   either supplying a source or accepting a paid one as a policy change. Inventing URLs is
   forbidden, so no agent can clear it.
4. **Run the generation flows on a real device.** The emulator job *does* execute
   `connectedDevDebugAndroidTest` — an earlier version of this item claimed it only compiled
   them, which was wrong and is corrected above. What remains untested is a **physical phone**:
   nothing has watched a real three-minute wait on real hardware, and battery and thermal
   behaviour of both polling loops is still unobserved. The emulator is not a phone.
5. **Vocabulary expansion** for one deliberately-uncurated group — mobile (5 roles) is the
   best candidate, since Android/iOS/Flutter/React Native skills are assessable under the
   existing `technical` and `coding` types, unlike the Core Engineering domain skills.
6. **M5.3-G full verification**, which is mostly a restatement of (1): it cannot be done without CI.

**An audit lesson worth keeping.** Role-level learning passed every test it had and was
unreachable. Route-contract tests proved the builder matched the pattern; none proved anyone
called the builder. When a feature is "done but invisible", check for a caller, not a test.

**The same lesson, twice more.** `resources_for_role(gap_skills=...)` had a passing test and no
production caller. Three copies of `evidenceStateDisplay` had a comment demanding they stay
identical and no test checking that they did. Grep for callers of anything that looks finished;
a green test proves the code works, never that anything runs it.

**A third lesson, from this cycle.** This tracker's own async recommendation was wrong in two
places — it proposed a `PlacementPath` status column that a partial unique index makes impossible,
and a client-side pending-operation store that neither endpoint needs. Both are recorded above
rather than quietly replaced. A plan written from a grep is a hypothesis; the code is the
authority, and a tracker that edits away its own mistakes stops being evidence of anything.

**A fourth lesson, and the expensive one. A hung test reports nothing.** The loop above ran
for three and a half hours at full CPU inside `testDevDebugUnitTest` — coroutine
#1,621,152,611 — and produced no `FAILED` line, no JUnit XML and no exit code, because a
test that never finishes is not a test that fails. The suite looked like it was still
working. It was found by noticing a build that had not written a line in 3h39m and taking a
thread dump of the JVM, which named the two methods calling each other in four frames.

Two things follow. A build that has gone quiet is a symptom, not patience required: check
the newest file under `app/build` and the worker's CPU time before waiting any longer. And
a fake that can be called without limit will let this happen again, so
`FakePlacementPathRepository` now refuses its 50th read — the cheapest possible conversion
of a silent multi-hour hang into an assertion failure in milliseconds.
