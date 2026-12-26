# Job Hunt OS API: M4 Phase 3 contract

This is the contract the Android client builds against. The routes are in
`app/api/job_applications.py` (prefix `/job-applications`) and the shapes are in
`app/schemas/job_applications.py`. The tests in `tests/api/test_job_application_*.py` pin the
behaviour described here. If this document and the code ever disagree, the code and its tests
are correct and this document needs fixing.

## Conventions

| Topic | Rule |
|---|---|
| Auth | `Authorization: Bearer <access token>` on every route. A missing or invalid token gets `401`. |
| Ownership | Every record belongs to the authenticated profile. Another student's id gets `404`, never `403`, so an id's existence is never revealed. |
| Request timestamps | ISO-8601 **with an offset**, e.g. `2027-01-10T09:30:00+05:30` or `...Z`. A timestamp without an offset gets `422`. Android resolves the offset from the device zone (`ZonedDateTime` → `OffsetDateTime`), which keeps DST correct. |
| Response timestamps | **UTC without an offset**, e.g. `2027-01-10T04:00:00` (fractional seconds may appear). Parse as `LocalDateTime` and attach `ZoneOffset.UTC`, then convert to the device zone for display and alarms. This is the existing M4 wire format. |
| Query-string timestamps | Percent-encode them: `+05:30` must be sent as `%2B05:30`, because a bare `+` decodes to a space. |
| Idempotency | Header `Idempotency-Key`, matching `^[A-Za-z0-9._:-]{8,64}$` (Android: `OperationKey.newKey()`). Mint one key per user action and reuse it on every retry of that action. The same key with the same body replays the original result and writes nothing. The same key with a different body gets `409`. A malformed key gets `400`. Keys are scoped to the profile. |
| Errors | `{"detail": "<message a student can read>"}`. Use: `404` not found or not yours; `409` the state forbids it (shown with the message); `422` invalid input. |

## Reminders

States are `pending`, `snoozed`, `completed` and `cancelled`. Kinds are `follow_up`,
`deadline` and `custom`.

```
pending --snooze--> snoozed --snooze--> snoozed
pending|snoozed --PATCH due_at--> pending          (snooze cleared)
pending|snoozed --complete--> completed            (terminal)
pending|snoozed --cancel----> cancelled            (terminal)
any --DELETE--> gone
```

| Method and path | Body | Result |
|---|---|---|
| `POST /job-applications/{application_id}/reminders` (keyed) | `{kind?, title, notes?, due_at}` | `201` with the reminder. Emits `reminder_created`. |
| `GET /job-applications/{application_id}/reminders` | | Every reminder on the application, in every state, ordered by `due_at`. This is the history. |
| `GET /job-applications/reminders/active` | | `{generated_at, reminders[]}`: pending and snoozed reminders, soonest `effective_due_at` first. **This is the reconciliation source.** |
| `GET /job-applications/reminders/{id}` | | The reminder. |
| `PATCH /job-applications/reminders/{id}` | `{kind?, title?, notes?, due_at?, clear_notes?}` | The reminder. A new `due_at` reschedules and returns a snoozed reminder to `pending`. No event. A finished reminder gets `409`. |
| `POST /job-applications/reminders/{id}/snooze` (keyed) | Exactly one of `{snooze_minutes: 5..43200}` or `{snoozed_until}` | The reminder, now `snoozed`. No event. A finished reminder gets `409`. A time outside 1 minute to 30 days ahead gets `422`. |
| `POST /job-applications/reminders/{id}/complete` | | The reminder, now `completed`. Emits `reminder_completed` once. Repeating it returns `200` with no new event. A cancelled reminder gets `409`. |
| `POST /job-applications/reminders/{id}/cancel` | | The reminder, now `cancelled`. Emits `reminder_cancelled` once. Repeating it returns `200` with no new event. A completed reminder gets `409`. |
| `DELETE /job-applications/reminders/{id}` | | `{deleted_reminder_ids: [id]}`. No event. A second delete gets `404`, which the client should treat as already done. |

The reminder object has these fields: `id`, `job_application_id`, `kind`, `title`, `notes`,
`due_at`, `status`, `snoozed_until`, `completed_at`, `effective_due_at`, `is_active`,
`is_overdue`, `created_at`, `updated_at`, and `application` (`{id, role_title, company_name,
status}`).

- `effective_due_at` is when the reminder should next alert: `snoozed_until` while snoozed,
  otherwise `due_at`. It is null once the reminder is finished. **Arm alarms from this field.**
- `is_overdue` is computed at read time. It is never a stored status.
- Limits: `due_at` may be up to 5 minutes in the past (clock skew) and up to 3 years ahead. A
  profile can have at most 100 active reminders; the next one gets `409`.

## Interviews

Interview rounds are stored on the existing `ApplicationInterview` table. They are not the AI
mock-interview feature at `/interviews`, which is unchanged.

| Method and path | Body | Result |
|---|---|---|
| `POST /job-applications/{application_id}/interviews` (keyed) | `InterviewCreate` | `201` with the interview. If `round` is omitted, the next round number is used. |
| `GET /job-applications/{application_id}/interviews` | | Scheduled rounds by time, then unscheduled ones. |
| `GET /job-applications/interviews/upcoming` | | `{generated_at, interviews[]}`: pending outcome, scheduled after now, across all applications, soonest first. **This is the interview-alarm reconciliation source.** |
| `GET /job-applications/interviews/{id}` | | The interview. |
| `PATCH /job-applications/interviews/{id}` | Every field is optional. `clear_*` flags empty a field. | The interview. |
| `POST /job-applications/interviews/{id}/cancel` | | Sets `outcome` to `cancelled`. Repeating it does nothing more. A recorded `passed`, `failed` or `no_show` gets `409`. |
| `DELETE /job-applications/interviews/{id}` | | `204` |

These are the accepted values:

- `interview_type`: `technical`, `hr`, `managerial`, `behavioral`, `assessment`, `other`, and the
  Phase 2 values `phone_screen`, `panel` and `final`.
- `mode`: `phone`, `video`, `onsite`, `online_assessment`.
- `outcome`: `pending`, `passed`, `failed`, `cancelled`, `no_show`.

The create body accepts `round` (1 to 20), `interview_type`, `mode`, `scheduled_at` (with an
offset, from 5 years back to 3 years ahead), `duration_minutes` (5 to 1440),
`location_or_link` (up to 1000 characters), `interviewer_name`, `recruiter_contact_id` (must be
yours), `prep_notes`, `outcome` and `feedback`.

The response adds three derived fields: `ends_at` (start plus duration), `meeting_url` and
`is_upcoming`. **Open only `meeting_url`.** It is non-null only for a link that passed the
server's public-`http(s)` check. A plain-text location such as "Tower B, Floor 4" comes back in
`location_or_link` with a null `meeting_url` and must never be linkified. A `javascript:`,
`data:`, `intent:` or `file:` value, or a link to a private host, is refused with `422`.

`DELETE /job-applications/{application_id}` now returns `{deleted_reminder_ids,
deleted_interview_ids}`. The client should cancel the local alarms for both lists.

## Notification feed

`GET /notifications/pending` items gained a `reference_id` field. For reminder events it is
the reminder id; for every other kind it is null.

| kind | Emitted when |
|---|---|
| `reminder_created` | A reminder is created (once, even if the request is retried with its key). |
| `reminder_completed` | The one request that completes it succeeds. |
| `reminder_cancelled` | The one request that cancels it succeeds. |

Rescheduling, snoozing and deleting emit nothing.

The feed's `delivered_at` is per profile, not per device: when one device acknowledges an
event, it is delivered for every device. A `reminder_*` event is therefore only a hint to
reconcile; it is not the source of truth, and it is not shown as a tray notification. On
receiving one, the client acknowledges it and runs reconciliation.

## Reconciliation (Android)

1. Fetch `GET /job-applications/reminders/active` and `GET /job-applications/interviews/upcoming`.
2. For each reminder, arm or replace the alarm at `effective_due_at`. Disarm any locally armed
   reminder alarm whose id is absent from the list. Do the same for interviews, with the alarm
   set to the interview start minus the client's lead time.
3. Run this on app launch, on resume, after boot, when a `reminder_*` feed event arrives, and
   after every local mutation.

When an alarm fires, check `GET /job-applications/reminders/active`:

| Server response | Client action |
|---|---|
| OK and the reminder is present | Show the notification. If it is snoozed until a later time, re-arm instead. |
| OK and the reminder is absent | Discard it silently (completed, cancelled or deleted elsewhere). |
| Network failure | Show it provisionally, then enqueue a retry that requires a network connection. If that retry finds the reminder gone, retract the notification. |

Notification actions (complete and snooze) always go through these endpoints. The device never
completes or snoozes a reminder locally only.

## Analytics

`GET /job-applications/analytics?start=&end=` takes both bounds with an offset and treats the
period as `[start, end)`. The default period is the 90 days ending now, and the maximum is 5
years. A reversed, empty or too-long period gets `422`.

```
{generated_at, period:{start,end},
 historical:{applications_submitted, withdrawn_before_response, eligible_applications,
             response_rate, interview_conversion, offer_rate,          // {numerator, denominator, rate|null}
             mean_time_to_first_response:{mean_hours|null, sample_size},
             by_source:[{source, applications_submitted, eligible_applications,
                         response_rate, interview_conversion, offer_rate}],
             is_small_sample, sample_note|null},
 current_pipeline:{total_applications, active_applications,
                   status_distribution:[{status, count}]},              // all 10 statuses
 definitions:{...}}                                                    // show these words verbatim
```

- The historical cohort is every application whose `applied_at` falls in the period. Its
  outcomes include responses that arrived after `end`.
- A rejection counts as a response. An application withdrawn before any response is removed
  from every denominator. An application withdrawn after a response stays in and counts as
  responded.
- `rate` is null when its denominator is 0. Show a dash, not 0%.
- When `is_small_sample` is true (fewer than 10 eligible applications), show `sample_note`
  next to the rates and never present them as conclusive.
- The current pipeline is where every application stands now, regardless of period. Keep it
  visually separate from the historical cohort.
- An application created directly in a later status, without ever passing through `applied`,
  has no applied date. It appears in the pipeline but in no cohort.

## Next Actions

`GET /job-applications/next-actions?limit=1..100` (default 20) returns `{generated_at,
actions[], total_available, dismissed_count}`.

Each action has `action_id`, `action_type`, `priority` (`high`, `medium` or `low`), `title`,
`explanation`, `explanation_source` (always `"rules"`), `subject_type`, `subject_id`,
`job_application_id`, `interview_id`, `reminder_id`, `relevant_date` and `fingerprint`.

| action_type | Priority | Fires when |
|---|---|---|
| `complete_overdue_reminder` | high | An active reminder's `effective_due_at` has passed. |
| `prepare_for_interview` | high within 48 hours, otherwise medium | A pending interview starts within 7 days and its application is still open. |
| `review_offer` | high | An application is at `offer`. |
| `follow_up_application` | medium | An application has been at applied, assessment or interview for 7 or more days with no activity, no active reminder and no upcoming interview. |
| `revisit_pipeline` | low | Open applications exist but none has had activity for 14 or more days. |
| `start_pipeline` | low | There are no open applications. |

Actions are ordered by priority, then `relevant_date`. Explanations state elapsed time ("2
hours ago") rather than dates. `relevant_date` is the exact UTC instant for the client to
format.

To dismiss an action, send `POST /job-applications/next-actions/dismissals` with
`{action_type, subject_type, subject_id, fingerprint}`, copied from the action. It returns
`204`. A dismissed action stays hidden until its inputs change: a snoozed or rescheduled
reminder, a moved interview, or new activity on the application all bring it back. Time
passing alone never does. If the action no longer exists, or its fingerprint has changed,
the request gets `409`; refresh and show the current list.

## Applications (Phase 2, unchanged)

These routes already existed and are listed here only so Android has the complete surface:

- `POST /job-applications`
- `GET /job-applications?status=&limit=&offset=`
- `GET|PATCH|DELETE /job-applications/{id}`
- `POST /job-applications/{id}/status` with `{to_status, note?}`; an illegal transition gets
  `409`.
- `GET /job-applications/{id}/status-history`
- `/companies` and `/recruiter-contacts` (CRUD)

Creating a second application from the same listing while one is active gets `409`, with
`detail.existing_application_id`. Manual duplicates are allowed.
