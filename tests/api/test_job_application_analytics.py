"""TALVIORA AI M4 Phase 3 -- application analytics through the API, plus the pure cohort maths.

Every scenario builds real status history through the transition endpoint under a pinned
clock, so the numbers asserted here are the ones the definitions in
app/services/job_applications/analytics.py promise -- in particular that a withdrawal before
any employer response leaves the denominator, a withdrawal after one does not, a rejection is
a response, and time-to-response is a mean, not a median.
"""

import datetime

import pytest

from app.services.job_applications import analytics
from tests.fixtures.job_hunt_os_helpers import BASE_NOW, create_application, freeze, iso, move, signup

H = datetime.timedelta(hours=1)
D = datetime.timedelta(days=1)


@pytest.fixture()
def frozen(monkeypatch):
    return freeze(monkeypatch)


@pytest.fixture()
def headers(client, frozen):
    return signup(client, "analytics@example.com")


def _analytics(client, headers, **params):
    resp = client.get("/job-applications/analytics", params=params, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _applied(client, headers, company, source="manual"):
    return create_application(client, headers, role_title="Analyst", company_name=company, status="applied", source=source)


def _at(frozen, when):
    frozen.now = when


@pytest.fixture()
def cohort(client, headers, frozen):
    """Five applications applied 20 days before BASE_NOW, with known outcomes:

    A rejected after 24h                       -> responded (a rejection is a response)
    B interview after 48h, offer after 100h    -> responded, interview stage, offer   (job_listing)
    C assessment after 120h, withdrawn at 150h -> responded; withdrawn AFTER a response, so it stays
    D no response                              -> eligible, not responded              (job_listing)
    E withdrawn after 10h, no response         -> withdrawn BEFORE a response: out of every rate

    Plus F applied 200 days back (outside the default 90-day window) and rejected 72h later, and
    G still saved (never applied, so in no cohort).
    """
    t0 = BASE_NOW - 20 * D
    _at(frozen, BASE_NOW - 200 * D)
    f = _applied(client, headers, "Foxtrot")
    _at(frozen, BASE_NOW - 200 * D + 72 * H)
    move(client, headers, f["id"], "rejected")

    _at(frozen, t0)
    a = _applied(client, headers, "Alpha")
    b = _applied(client, headers, "Bravo", source="job_listing")
    c = _applied(client, headers, "Charlie")
    d = _applied(client, headers, "Delta", source="job_listing")
    e = _applied(client, headers, "Echo")
    g = create_application(client, headers, company_name="Golf")

    for offset, app, to_status in [
        (10 * H, e, "withdrawn"),
        (24 * H, a, "rejected"),
        (48 * H, b, "interview"),
        (100 * H, b, "offer"),
        (120 * H, c, "assessment"),
        (150 * H, c, "withdrawn"),
    ]:
        _at(frozen, t0 + offset)
        move(client, headers, app["id"], to_status)

    _at(frozen, BASE_NOW)
    return {"A": a, "B": b, "C": c, "D": d, "E": e, "F": f, "G": g}


class TestHistoricalCohort:
    def test_the_default_period_is_the_ninety_days_ending_now(self, client, headers, cohort, frozen):
        body = _analytics(client, headers)
        assert body["generated_at"] == iso(BASE_NOW)
        assert body["period"] == {"start": iso(BASE_NOW - 90 * D), "end": iso(BASE_NOW)}

    def test_rates_follow_the_published_definitions(self, client, headers, cohort):
        h = _analytics(client, headers)["historical"]
        assert h["applications_submitted"] == 5
        assert h["withdrawn_before_response"] == 1
        assert h["eligible_applications"] == 4
        assert h["response_rate"] == {"numerator": 3, "denominator": 4, "rate": 0.75}
        assert h["interview_conversion"] == {"numerator": 1, "denominator": 4, "rate": 0.25}
        assert h["offer_rate"] == {"numerator": 1, "denominator": 4, "rate": 0.25}

    def test_time_to_first_response_is_the_mean_with_its_sample_size(self, client, headers, cohort):
        metric = _analytics(client, headers)["historical"]["mean_time_to_first_response"]
        # (24 + 48 + 120) / 3 -- the median would be 48.
        assert metric == {"mean_hours": 64.0, "sample_size": 3}

    def test_a_small_cohort_is_flagged_as_not_conclusive(self, client, headers, cohort):
        h = _analytics(client, headers)["historical"]
        assert h["is_small_sample"] is True
        assert h["sample_note"] == "Based on 4 applications. That is too few to treat these rates as reliable."

    def test_source_performance_splits_the_same_cohort(self, client, headers, cohort):
        by_source = {row["source"]: row for row in _analytics(client, headers)["historical"]["by_source"]}
        assert set(by_source) == {"job_listing", "manual"}
        listing, manual = by_source["job_listing"], by_source["manual"]
        assert (listing["applications_submitted"], listing["eligible_applications"]) == (2, 2)
        assert listing["response_rate"]["rate"] == 0.5
        assert listing["interview_conversion"]["rate"] == 0.5
        assert listing["offer_rate"]["rate"] == 0.5
        assert (manual["applications_submitted"], manual["eligible_applications"]) == (3, 2)
        assert manual["response_rate"] == {"numerator": 2, "denominator": 2, "rate": 1.0}
        assert manual["offer_rate"] == {"numerator": 0, "denominator": 2, "rate": 0.0}

    def test_an_explicit_period_selects_its_own_cohort(self, client, headers, cohort):
        body = _analytics(
            client,
            headers,
            start=(BASE_NOW - 210 * D).replace(tzinfo=datetime.timezone.utc).isoformat(),
            end=(BASE_NOW - 150 * D).replace(tzinfo=datetime.timezone.utc).isoformat(),
        )
        h = body["historical"]
        assert h["applications_submitted"] == 1
        assert h["response_rate"]["rate"] == 1.0
        assert h["mean_time_to_first_response"] == {"mean_hours": 72.0, "sample_size": 1}
        assert h["sample_note"] == "Based on 1 application. That is too few to treat these rates as reliable."

    def test_a_response_after_the_period_ends_still_counts_for_that_cohort(self, client, headers, cohort):
        # F applied at -200d and was rejected 72h later: a period ending one hour after F applied
        # still credits F with that later response.
        start = BASE_NOW - 200 * D - H
        end = BASE_NOW - 200 * D + H
        h = _analytics(
            client,
            headers,
            start=start.replace(tzinfo=datetime.timezone.utc).isoformat(),
            end=end.replace(tzinfo=datetime.timezone.utc).isoformat(),
        )["historical"]
        assert h["applications_submitted"] == 1
        assert h["response_rate"]["numerator"] == 1

    def test_offsets_in_the_period_bounds_are_honoured(self, client, headers, cohort):
        # 20 days back at 12:00 UTC is 17:30 at +05:30. A start one minute later excludes the
        # five applications made at that instant.
        t0 = BASE_NOW - 20 * D
        just_after = (t0 + datetime.timedelta(hours=5, minutes=31)).strftime("%Y-%m-%dT%H:%M:%S+05:30")
        assert _analytics(client, headers, start=just_after)["historical"]["applications_submitted"] == 0
        just_before = (t0 + datetime.timedelta(hours=5, minutes=29)).strftime("%Y-%m-%dT%H:%M:%S+05:30")
        assert _analytics(client, headers, start=just_before)["historical"]["applications_submitted"] == 5


class TestEdgeCohorts:
    def test_no_applications_means_no_rates_rather_than_zero(self, client, headers):
        h = _analytics(client, headers)["historical"]
        assert h["applications_submitted"] == 0
        assert h["response_rate"] == {"numerator": 0, "denominator": 0, "rate": None}
        assert h["mean_time_to_first_response"] == {"mean_hours": None, "sample_size": 0}
        assert h["sample_note"] == "No applications were submitted in this period, so there is nothing to measure yet."

    def test_a_cohort_withdrawn_entirely_before_any_response_has_nothing_to_measure(self, client, headers, frozen):
        _at(frozen, BASE_NOW - 3 * D)
        app = _applied(client, headers, "Kilo")
        move(client, headers, app["id"], "withdrawn")
        _at(frozen, BASE_NOW)
        h = _analytics(client, headers)["historical"]
        assert (h["applications_submitted"], h["withdrawn_before_response"], h["eligible_applications"]) == (1, 1, 0)
        assert h["response_rate"]["rate"] is None
        assert h["sample_note"].startswith("Every application in this period was withdrawn")

    def test_status_changes_before_applying_are_ignored(self, client, headers, frozen):
        # saved -> on_hold -> assessment happens before the student ever applies; only what
        # follows the first "applied" can be an employer response.
        _at(frozen, BASE_NOW - 10 * D)
        app = create_application(client, headers, company_name="Lima")
        move(client, headers, app["id"], "on_hold")
        move(client, headers, app["id"], "assessment")
        move(client, headers, app["id"], "on_hold")
        _at(frozen, BASE_NOW - 9 * D)
        move(client, headers, app["id"], "applied")
        _at(frozen, BASE_NOW - 9 * D + 30 * H)
        move(client, headers, app["id"], "rejected")
        _at(frozen, BASE_NOW)
        h = _analytics(client, headers)["historical"]
        assert h["applications_submitted"] == 1
        assert h["mean_time_to_first_response"] == {"mean_hours": 30.0, "sample_size": 1}
        assert h["interview_conversion"]["numerator"] == 0

    def test_ten_eligible_applications_are_no_longer_a_small_sample(self, client, headers, frozen):
        _at(frozen, BASE_NOW - 5 * D)
        for index in range(10):
            _applied(client, headers, f"Company {index}")
        _at(frozen, BASE_NOW)
        h = _analytics(client, headers)["historical"]
        assert h["eligible_applications"] == 10
        assert h["is_small_sample"] is False
        assert h["sample_note"] is None


class TestCurrentPipeline:
    def test_the_pipeline_counts_every_application_by_status_regardless_of_period(self, client, headers, cohort):
        pipeline = _analytics(client, headers)["current_pipeline"]
        assert pipeline["total_applications"] == 7
        # B (offer), D (applied) and G (saved) are open; A, F rejected and C, E withdrawn are not.
        assert pipeline["active_applications"] == 3
        counts = {row["status"]: row["count"] for row in pipeline["status_distribution"]}
        assert counts == {
            "saved": 1,
            "interested": 0,
            "preparing": 0,
            "applied": 1,
            "assessment": 0,
            "interview": 0,
            "offer": 1,
            "rejected": 2,
            "withdrawn": 2,
            "on_hold": 0,
        }

    def test_a_status_change_shows_on_the_next_read(self, client, headers, cohort):
        move(client, headers, cohort["D"]["id"], "interview")
        body = _analytics(client, headers)
        assert body["historical"]["response_rate"]["numerator"] == 4
        assert body["historical"]["interview_conversion"]["numerator"] == 2


class TestRequests:
    def test_the_definitions_ship_with_the_numbers(self, client, headers):
        definitions = _analytics(client, headers)["definitions"]
        assert set(definitions) >= {
            "applications_submitted",
            "withdrawn_before_response",
            "eligible_applications",
            "response_rate",
            "interview_conversion",
            "offer_rate",
            "mean_time_to_first_response",
            "active_applications",
        }
        assert "rejection counts as a response" in definitions["employer_response"]

    @pytest.mark.parametrize(
        "params",
        [
            {"start": "2027-01-04T00:00:00"},  # no offset
            {"start": "2027-01-05T00:00:00+00:00", "end": "2027-01-04T00:00:00+00:00"},  # reversed
            {"start": "2027-01-04T00:00:00+00:00", "end": "2027-01-04T00:00:00+00:00"},  # empty
            {"start": "2020-01-01T00:00:00+00:00", "end": "2027-01-04T00:00:00+00:00"},  # > 5 years
            {"start": "not-a-date"},
        ],
    )
    def test_invalid_periods_are_refused(self, client, headers, params):
        resp = client.get("/job-applications/analytics", params=params, headers=headers)
        assert resp.status_code == 422

    def test_analytics_are_per_profile(self, client, headers, cohort):
        other = signup(client, "analytics-other@example.com")
        body = _analytics(client, other)
        assert body["historical"]["applications_submitted"] == 0
        assert body["current_pipeline"]["total_applications"] == 0
        # ...and the other student's activity never reaches this one's numbers.
        create_application(client, other, company_name="Other Co", status="applied")
        assert _analytics(client, headers)["historical"]["applications_submitted"] == 5


def _row(applied_hours=0.0, response_hours=None, withdrawn_hours=None, interview=False, offer=False, source="manual"):
    base = datetime.datetime(2027, 1, 1)
    return analytics.CohortRow(
        application_id=1,
        source=source,
        applied_at=base + datetime.timedelta(hours=applied_hours),
        first_response_at=None if response_hours is None else base + datetime.timedelta(hours=response_hours),
        withdrawn_at=None if withdrawn_hours is None else base + datetime.timedelta(hours=withdrawn_hours),
        reached_interview=interview,
        reached_offer=offer,
    )


class TestCohortMaths:
    def test_the_mean_is_not_the_median(self):
        summary = analytics.summarise([_row(response_hours=1), _row(response_hours=2), _row(response_hours=100)])
        assert summary.mean_response_hours == 34.3

    def test_withdrawn_before_a_response_leaves_the_denominator(self):
        summary = analytics.summarise([_row(withdrawn_hours=5), _row(response_hours=10)])
        assert (summary.submitted, summary.withdrawn_before_response, summary.eligible, summary.responded) == (2, 1, 1, 1)

    def test_withdrawn_after_a_response_stays_and_counts_as_responded(self):
        summary = analytics.summarise([_row(response_hours=10, withdrawn_hours=20)])
        assert (summary.eligible, summary.responded) == (1, 1)

    def test_a_withdrawal_recorded_at_the_same_instant_as_a_response_follows_it(self):
        # withdrawn is terminal, so a response can never come after it; equal timestamps mean
        # the response was first.
        assert _row(response_hours=10, withdrawn_hours=10).withdrawn_before_response is False

    def test_rates_are_none_without_a_denominator(self):
        assert analytics._rate(0, 0).rate is None
        assert analytics._rate(1, 3).rate == 0.3333
