"""M7 -- D-17 and D-18: publisher migrations, redirect classification, and manual review.

Two defects found by actually running the M5.2 reverification script against the live catalogue:

  * **D-17** `docs.cloud.google.com` was missing from the reviewed allowlist, so the two curated
    Google Cloud documentation resources -- both answering HTTP 200 -- were judged suspicious.
  * **D-18** the script could not tell a publisher reorganising its own documentation apart from
    a curated path decaying into a parked domain. With `--apply` it would have deactivated both
    Google Cloud rows: two perfectly good resources silently removed from students' roadmaps.

Every test here is offline. `httpx.MockTransport` stands in for the network so CI never depends
on a third-party site being up, and never sends a request to one. That is the same property the
script itself is built around: the only code allowed to reach the internet is a maintainer
command, and not the test suite that proves it works.
"""

import datetime

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database.base import Base
from app.models.learning_resource import (
    VERIFICATION_CURATED,
    VERIFICATION_INACTIVE,
    VERIFICATION_LINK_CHECKED,
    VERIFICATION_SOURCE_CURATED_SEED,
    VERIFICATION_SOURCE_MAINTAINER_CHECK,
    LearningResource,
)
from app.services import resource_verification
from app.services.resource_verification import ResourceUrlRejected
from scripts import reverify_learning_resources as reverify


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def _resource(db, **overrides) -> LearningResource:
    defaults = dict(
        canonical_skill_id=None,
        skill_name="Python",
        skill_name_folded="python",
        title="The Python Tutorial",
        provider="Python",
        url="https://docs.python.org/3/tutorial/index.html",
        url_host="docs.python.org",
        resource_type="official_tutorial",
        difficulty="beginner",
        language="en",
        estimated_minutes=None,
        pricing="free",
        description=None,
        verification_status=VERIFICATION_CURATED,
        verification_source=VERIFICATION_SOURCE_CURATED_SEED,
        last_verified_at=None,
        provenance="seeded",
        is_active=True,
    )
    defaults.update(overrides)
    row = LearningResource(**defaults)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _client(handler) -> httpx.Client:
    """An httpx client whose every request is answered by `handler`. Never touches the network.

    Redirect following is deliberately not configured here. `_check` passes
    `follow_redirects=True` on the request itself, which overrides any client-level setting, so
    stating one here would only mislead a reader into thinking it governed these tests.
    """
    return httpx.Client(transport=httpx.MockTransport(handler))


def _always(response_or_exc):
    def handler(request: httpx.Request) -> httpx.Response:
        if isinstance(response_or_exc, BaseException):
            raise response_or_exc
        return response_or_exc

    return handler


# ------------------------------------------------------------------ D-17: publisher allowlist


class TestPublisherAllowlist:
    def test_both_curated_google_cloud_urls_are_accepted(self):
        """The exact two URLs that D-17 broke. Named explicitly so a regression is unmissable."""
        assert resource_verification.validate_url("https://cloud.google.com/docs") == "cloud.google.com"
        assert (
            resource_verification.validate_url("https://cloud.google.com/bigquery/docs")
            == "cloud.google.com"
        )

    def test_the_migrated_documentation_host_is_now_reviewed(self):
        assert (
            resource_verification.validate_url("https://docs.cloud.google.com/bigquery/docs")
            == "docs.cloud.google.com"
        )

    def test_the_two_google_cloud_hosts_name_the_same_publisher(self):
        """Load-bearing: this equality is what lets a migration be told from a hijack."""
        assert resource_verification.publisher_of("cloud.google.com") == resource_verification.publisher_of(
            "docs.cloud.google.com"
        )

    def test_adding_a_host_did_not_turn_the_allowlist_into_a_pattern(self):
        """A sibling host being reviewed must not admit arbitrary subdomains of either host."""
        for url in (
            "https://evil.docs.cloud.google.com/x",
            "https://docs.cloud.google.com.evil.test/x",
            "https://notdocs.cloud.google.com/x",
            "https://cloud.google.com.evil.test/x",
        ):
            with pytest.raises(ResourceUrlRejected, match="allowlist"):
                resource_verification.validate_url(url)

    @pytest.mark.parametrize(
        "url",
        [
            "https://docs-cloud-google.com/x",          # hyphens for dots
            "https://docs.cloud.google.co/x",           # truncated TLD
            "https://docs.cloud.googIe.com/x",           # capital I for lowercase l
            "https://xn--docs-cloud-google-fib.com/x",  # punycode lookalike
            "https://docs.cloud.google.com.co/x",       # extra TLD
        ],
    )
    def test_a_lookalike_domain_is_not_accepted(self, url):
        # `match` pins the *reason*: each of these must be refused for not being a reviewed
        # publisher, not incidentally for a port, a scheme or a length limit.
        with pytest.raises(ResourceUrlRejected, match="allowlist"):
            resource_verification.validate_url(url)

    @pytest.mark.parametrize(
        "url",
        [
            "https://docs.cloud.google.com@evil.test/x",   # the real host is evil.test
            "https://evil.test/docs.cloud.google.com",     # host in the path
            "https://evil.test#docs.cloud.google.com",     # host in the fragment
            "https://evil.test?u=docs.cloud.google.com",   # host in the query
            "https://docs.cloud.google.com:8443/x",        # non-default port
        ],
    )
    def test_a_deceptive_hostname_format_cannot_smuggle_an_allowlisted_name(self, url):
        """Each of these *contains* an approved host as a substring and is still rejected.

        That is the point of comparing parsed hostnames against dictionary keys rather than
        searching the URL text: a substring test would pass every one of these.
        """
        with pytest.raises(ResourceUrlRejected):
            resource_verification.validate_url(url)

    def test_host_comparison_is_case_insensitive_but_still_exact(self):
        assert (
            resource_verification.validate_url("https://DOCS.CLOUD.GOOGLE.COM/bigquery")
            == "docs.cloud.google.com"
        )

    def test_a_trailing_dot_fqdn_is_not_silently_accepted(self):
        with pytest.raises(ResourceUrlRejected, match="allowlist"):
            resource_verification.validate_url("https://docs.cloud.google.com./x")

    def test_every_allowlisted_host_still_has_a_tier_and_a_publisher(self):
        for host in resource_verification.allowlisted_hosts():
            assert resource_verification.tier_of(host)
            assert resource_verification.publisher_of(host)


# -------------------------------------------------------------- D-18: redirect classification


class TestRedirectClassification:
    def test_staying_on_the_curated_host_is_recognised(self):
        disposition, _ = resource_verification.classify_redirect(
            "docs.python.org", "https://docs.python.org/3/tutorial/"
        )
        assert disposition == resource_verification.REDIRECT_SAME_HOST

    def test_a_publisher_moving_its_own_docs_is_a_migration_not_a_hijack(self):
        """The exact D-18 case: cloud.google.com -> docs.cloud.google.com."""
        disposition, detail = resource_verification.classify_redirect(
            "cloud.google.com", "https://docs.cloud.google.com/bigquery/docs"
        )
        assert disposition == resource_verification.REDIRECT_PUBLISHER_MIGRATION
        assert "Google Cloud" in detail

    def test_an_unrelated_host_is_off_allowlist(self):
        disposition, detail = resource_verification.classify_redirect(
            "cloud.google.com", "https://parked-domain.test/for-sale"
        )
        assert disposition == resource_verification.REDIRECT_OFF_ALLOWLIST
        assert "not a reviewed publisher" in detail

    def test_a_different_reviewed_publisher_is_flagged_rather_than_accepted(self):
        """Reviewed is not the same as correct: this row claims a publisher it no longer reaches."""
        disposition, detail = resource_verification.classify_redirect(
            "docs.python.org", "https://leetcode.com/studyplan/"
        )
        assert disposition == resource_verification.REDIRECT_CROSS_PUBLISHER
        assert "LeetCode" in detail

    def test_a_destination_with_no_readable_host_is_not_called_fine(self):
        disposition, _ = resource_verification.classify_redirect("docs.python.org", "not-a-url")
        assert disposition == resource_verification.REDIRECT_UNREADABLE

    @pytest.mark.parametrize(
        "final_url",
        [
            "https://docs.cloud.google.com.evil.test/x",
            "https://evil.test/?next=https://docs.cloud.google.com",
            "https://docs.cloud.google.com@evil.test/x",
        ],
    )
    def test_classification_is_not_fooled_by_an_allowlisted_name_in_the_url_text(self, final_url):
        disposition, _ = resource_verification.classify_redirect("cloud.google.com", final_url)
        assert disposition == resource_verification.REDIRECT_OFF_ALLOWLIST

    def test_an_unreviewed_origin_host_cannot_launder_itself_into_a_migration(self):
        """Defensive: a row whose own host is not reviewed never reaches `publisher_migration`."""
        disposition, _ = resource_verification.classify_redirect(
            "never-reviewed.test", "https://docs.cloud.google.com/x"
        )
        assert disposition == resource_verification.REDIRECT_CROSS_PUBLISHER

    def test_an_unreviewed_host_cannot_certify_itself_by_staying_put(self):
        """H-1 regression: staying on the same host is not by itself a reason to trust it.

        `same_host` used to be decided before allowlist membership was ever consulted, so a row
        on a host nobody reviewed was classified `same_host` purely because it had not moved.
        That is strictly weaker than the behaviour this script shipped with, where any final host
        outside the allowlist -- including the origin itself -- was reported as suspicious.

        The hole is not reachable through today's catalogue, whose every row sits on a reviewed
        host. It opens the moment a host is *removed* from the allowlist after review: the rows
        already seeded on it keep being checked, and would start collecting maintainer
        verification stamps for a publisher the allowlist no longer vouches for.
        """
        assert "never-reviewed.test" not in resource_verification.HOST_ALLOWLIST

        disposition, detail = resource_verification.classify_redirect(
            "never-reviewed.test", "https://never-reviewed.test/x"
        )
        assert disposition == resource_verification.REDIRECT_OFF_ALLOWLIST
        assert disposition != resource_verification.REDIRECT_SAME_HOST
        assert "not a reviewed publisher" in detail

    def test_an_unreviewed_origin_moving_to_another_unreviewed_host_is_off_allowlist(self):
        """The neighbouring case: neither end of the hop is a reviewed publisher."""
        disposition, _ = resource_verification.classify_redirect(
            "never-reviewed.test", "https://also-never-reviewed.test/x"
        )
        assert disposition == resource_verification.REDIRECT_OFF_ALLOWLIST

    def test_the_other_reviewed_publisher_pair_still_migrates(self):
        """OWASP is the only allowlist pair besides Google Cloud that shares a publisher.

        Pinned so the H-1 membership gate is visibly not a regression for legitimate migrations:
        both hosts are reviewed, so the hop is still recognised as the publisher's own move.
        """
        disposition, detail = resource_verification.classify_redirect(
            "owasp.org", "https://cheatsheetseries.owasp.org/index.html"
        )
        assert disposition == resource_verification.REDIRECT_PUBLISHER_MIGRATION
        assert "OWASP" in detail


# ------------------------------------------------------------------------ per-resource outcomes


class TestCheckOutcomes:
    def test_http_200_on_the_curated_host_is_alive(self, db):
        row = _resource(db)
        with _client(_always(httpx.Response(200))) as client:
            outcome, detail = reverify._check(client, row)
        assert outcome == reverify.OUTCOME_ALIVE
        assert "200" in detail

    @pytest.mark.parametrize("status", [301, 302, 307, 308])
    def test_a_redirect_that_lands_back_on_the_curated_host_is_alive(self, db, status):
        row = _resource(db)

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/3/tutorial/index.html":
                return httpx.Response(status, headers={"Location": "https://docs.python.org/3/tutorial/"})
            return httpx.Response(200)

        with _client(handler) as client:
            outcome, _ = reverify._check(client, row)
        assert outcome == reverify.OUTCOME_ALIVE

    def test_a_redirect_to_the_same_publishers_new_host_is_alive(self, db):
        """D-18 regression. Before this change the verdict was `redirected_off_allowlist`."""
        row = _resource(db, url="https://cloud.google.com/bigquery/docs", url_host="cloud.google.com")

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "cloud.google.com":
                return httpx.Response(302, headers={"Location": "https://docs.cloud.google.com/bigquery/docs"})
            return httpx.Response(200)

        with _client(handler) as client:
            outcome, detail = reverify._check(client, row)
        assert outcome == reverify.OUTCOME_ALIVE
        assert "Google Cloud" in detail

    def test_a_redirect_to_an_unrelated_host_is_still_suspicious(self, db):
        """The protection D-18's fix must not weaken."""
        row = _resource(db)

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "docs.python.org":
                return httpx.Response(302, headers={"Location": "https://parked-domain.test/for-sale"})
            return httpx.Response(200)

        with _client(handler) as client:
            outcome, _ = reverify._check(client, row)
        assert outcome == reverify.OUTCOME_OFF_ALLOWLIST

    def test_a_hijacked_redirect_cannot_hide_behind_a_403(self, db):
        """Where it landed is decided before what it answered."""
        row = _resource(db)

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "docs.python.org":
                return httpx.Response(302, headers={"Location": "https://parked-domain.test/x"})
            return httpx.Response(403)

        with _client(handler) as client:
            outcome, _ = reverify._check(client, row)
        assert outcome == reverify.OUTCOME_OFF_ALLOWLIST

    def test_a_200_from_an_unreviewed_host_is_not_certified(self, db):
        """H-1 regression, end to end: the checker must not stamp an unreviewed host as alive.

        This is the outcome that mattered -- `alive` is in `_OUTCOMES_THAT_WRITE`, so under
        `--apply` the buggy classification wrote `link_checked` + `maintainer_link_check` onto a
        row whose publisher was never reviewed. The verdict asserted here is the one the script
        shipped with: landed somewhere nobody reviewed, and therefore suspicious.
        """
        row = _resource(db, url="https://never-reviewed.test/x", url_host="never-reviewed.test")
        assert row.url_host not in resource_verification.HOST_ALLOWLIST

        with _client(_always(httpx.Response(200))) as client:
            outcome, detail = reverify._check(client, row)

        assert outcome == reverify.OUTCOME_OFF_ALLOWLIST
        assert outcome != reverify.OUTCOME_ALIVE
        assert "not a reviewed publisher" in detail
        # Still governed by the existing --apply policy for this outcome: deactivate, never
        # delete, and never silently mark checked.
        assert outcome in reverify._OUTCOMES_THAT_WRITE
        assert outcome not in reverify.MANUAL_REVIEW_OUTCOMES

    def test_apply_deactivates_an_unreviewed_host_rather_than_certifying_it(self, db):
        """The write side of H-1: confirm the row is deactivated, not marked `link_checked`."""
        row = _resource(db, url="https://never-reviewed.test/x", url_host="never-reviewed.test")
        reverify.run(
            apply_changes=True,
            host=None,
            limit=None,
            session=db,
            transport=httpx.MockTransport(_always(httpx.Response(200))),
        )
        db.expire_all()
        assert row.verification_status == VERIFICATION_INACTIVE
        assert row.is_active is False
        assert row.verification_status != VERIFICATION_LINK_CHECKED

    @pytest.mark.parametrize("status", [401, 403, 429])
    def test_a_refused_automated_request_is_not_a_dead_link(self, db, status):
        row = _resource(db)
        with _client(_always(httpx.Response(status))) as client:
            outcome, detail = reverify._check(client, row)
        assert outcome == reverify.OUTCOME_ACCESS_RESTRICTED
        assert outcome in reverify.MANUAL_REVIEW_OUTCOMES
        assert "not a dead link" in detail

    @pytest.mark.parametrize("status", [404, 410, 500, 503])
    def test_the_reviewed_host_saying_the_page_is_not_there_is_gone(self, db, status):
        row = _resource(db)
        with _client(_always(httpx.Response(status))) as client:
            outcome, _ = reverify._check(client, row)
        assert outcome == reverify.OUTCOME_GONE

    @pytest.mark.parametrize(
        "exc",
        [
            httpx.ConnectTimeout("timed out"),
            httpx.ReadTimeout("read timed out"),
            httpx.ConnectError("certificate verify failed: unable to get local issuer certificate"),
            httpx.RemoteProtocolError("malformed HTTP response"),
        ],
        ids=["connect_timeout", "read_timeout", "tls_failure", "malformed_response"],
    )
    def test_a_transport_failure_says_nothing_about_the_resource(self, db, exc):
        row = _resource(db)
        with _client(_always(exc)) as client:
            outcome, detail = reverify._check(client, row)
        assert outcome == reverify.OUTCOME_UNREACHABLE
        assert type(exc).__name__ in detail

    def test_an_unrequestable_url_is_reported_rather_than_raised(self, db):
        row = _resource(db, url="https://", url_host="")
        with _client(_always(httpx.Response(200))) as client:
            outcome, _ = reverify._check(client, row)
        assert outcome not in reverify._OUTCOMES_THAT_WRITE


# ------------------------------------------------------------------------------- run() modes


class TestRunModes:
    def test_dry_run_writes_nothing(self, db, capsys):
        row = _resource(db)
        rc = reverify.run(
            apply_changes=False,
            host=None,
            limit=None,
            session=db,
            transport=httpx.MockTransport(_always(httpx.Response(200))),
        )
        db.expire_all()
        assert rc == 0
        assert row.verification_status == VERIFICATION_CURATED
        assert row.last_verified_at is None
        assert row.verification_source == VERIFICATION_SOURCE_CURATED_SEED
        assert "Dry run" in capsys.readouterr().out

    def test_apply_records_a_live_resource_as_link_checked(self, db):
        row = _resource(db)
        reverify.run(
            apply_changes=True,
            host=None,
            limit=None,
            session=db,
            transport=httpx.MockTransport(_always(httpx.Response(200))),
        )
        db.expire_all()
        assert row.verification_status == VERIFICATION_LINK_CHECKED
        assert row.verification_source == VERIFICATION_SOURCE_MAINTAINER_CHECK
        assert row.last_verified_at is not None
        assert row.is_active is True

    def test_apply_deactivates_only_a_genuinely_bad_destination(self, db):
        gone = _resource(db, title="Gone", url="https://docs.python.org/3/removed/", url_host="docs.python.org")
        restricted = _resource(db, title="Walled", url="https://leetcode.com/studyplan/", url_host="leetcode.com")

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404 if request.url.host == "docs.python.org" else 403)

        reverify.run(
            apply_changes=True,
            host=None,
            limit=None,
            session=db,
            transport=httpx.MockTransport(handler),
        )
        db.expire_all()
        assert gone.verification_status == VERIFICATION_INACTIVE
        assert gone.is_active is False
        # The bot-walled row is untouched: still curated, still active, still offered.
        assert restricted.verification_status == VERIFICATION_CURATED
        assert restricted.is_active is True
        assert restricted.last_verified_at is None

    def test_rows_needing_a_human_are_listed_not_buried(self, db, capsys):
        _resource(db, title="Walled", url="https://leetcode.com/studyplan/", url_host="leetcode.com")
        reverify.run(
            apply_changes=False,
            host=None,
            limit=None,
            session=db,
            transport=httpx.MockTransport(_always(httpx.Response(403))),
        )
        out = capsys.readouterr().out
        assert "MANUAL REVIEW REQUIRED (1)" in out
        assert "leetcode.com/studyplan" in out

    def test_applying_twice_reaches_the_same_state(self, db):
        """Idempotency: re-running must not flip a verdict or compound an edit."""
        row = _resource(db)
        transport = httpx.MockTransport(_always(httpx.Response(200)))
        reverify.run(apply_changes=True, host=None, limit=None, session=db, transport=transport)
        db.expire_all()
        first_status, first_source = row.verification_status, row.verification_source

        reverify.run(apply_changes=True, host=None, limit=None, session=db, transport=transport)
        db.expire_all()
        assert (row.verification_status, row.verification_source) == (first_status, first_source)
        assert row.verification_status == VERIFICATION_LINK_CHECKED
        assert row.is_active is True

    def test_a_resource_the_checker_once_deactivated_is_not_silently_revived(self, db):
        """An `inactive` row that now answers 200 is a curation decision, and the script owns it.

        Pinned because the alternative -- leaving it inactive forever -- would be invisible, and
        whichever way it goes it must be a stated behaviour rather than an accident.
        """
        row = _resource(db, verification_status=VERIFICATION_INACTIVE, is_active=False,
                        last_verified_at=datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc))
        reverify.run(
            apply_changes=True,
            host=None,
            limit=None,
            session=db,
            transport=httpx.MockTransport(_always(httpx.Response(200))),
        )
        db.expire_all()
        assert row.verification_status == VERIFICATION_LINK_CHECKED
        assert row.is_active is False, "reactivation is a curation decision, not a liveness one"

    def test_an_interruption_leaves_the_catalogue_exactly_as_it_was(self, db):
        """Rollback: a pass that does not finish must not leave half the catalogue 'checked'."""
        first = _resource(db, title="First")
        second = _resource(db, title="Second", url="https://docs.python.org/3/library/", url_host="docs.python.org")
        seen = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["n"] += 1
            if seen["n"] > 1:
                raise KeyboardInterrupt("maintainer pressed Ctrl-C mid-pass")
            return httpx.Response(200)

        with pytest.raises(KeyboardInterrupt):
            reverify.run(
                apply_changes=True,
                host=None,
                limit=None,
                session=db,
                transport=httpx.MockTransport(handler),
            )

        db.expire_all()
        for row in (first, second):
            assert row.verification_status == VERIFICATION_CURATED
            assert row.last_verified_at is None

    def test_no_resource_row_is_ever_deleted(self, db):
        rows = [
            _resource(db, title="Alive"),
            _resource(db, title="Gone", url="https://docs.python.org/3/removed/", url_host="docs.python.org"),
            _resource(db, title="Walled", url="https://leetcode.com/studyplan/", url_host="leetcode.com"),
        ]
        ids_before = sorted(r.id for r in rows)

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "leetcode.com":
                return httpx.Response(429)
            return httpx.Response(404 if "removed" in request.url.path else 200)

        reverify.run(
            apply_changes=True,
            host=None,
            limit=None,
            session=db,
            transport=httpx.MockTransport(handler),
        )
        db.expire_all()
        assert sorted(r.id for r in db.query(LearningResource).all()) == ids_before

    def test_the_outbound_gate_still_refuses_without_its_flag(self, capsys):
        assert reverify.main([]) == 2
        assert "Refusing to run" in capsys.readouterr().err

    def test_every_outcome_is_counted_and_classified_exactly_once(self, db, capsys):
        """The outcome vocabulary is maintained in three places; they must not drift apart.

        `run()` keeps a `counts` dict, and the write and manual-review policies are separate
        tuples. Adding a seventh outcome without extending `counts` raises `KeyError` partway
        through a pass -- survivable now that the pass rolls back, but it still aborts the run.
        Driving `run()` rather than introspecting the dict is what makes this catch that.
        """
        outcomes = {
            name: value
            for name, value in vars(reverify).items()
            if name.startswith("OUTCOME_") and isinstance(value, str)
        }
        assert len(outcomes) == 6, f"vocabulary changed: {sorted(outcomes)}"

        _resource(db)
        reverify.run(
            apply_changes=False,
            host=None,
            limit=None,
            session=db,
            transport=httpx.MockTransport(_always(httpx.Response(200))),
        )
        summary = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("Summary:")]
        assert len(summary) == 1
        for value in outcomes.values():
            assert f"{value}=" in summary[0], f"{value!r} is not tallied by run()"

        # Each outcome either writes to the row, asks for a human, or means "retry later".
        # Overlapping the first two would make a row both decided and pending.
        writes = set(reverify._OUTCOMES_THAT_WRITE)
        review = set(reverify.MANUAL_REVIEW_OUTCOMES)
        assert writes.isdisjoint(review)
        assert writes | review | {reverify.OUTCOME_UNREACHABLE} == set(outcomes.values())
