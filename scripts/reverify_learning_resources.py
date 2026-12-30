"""Maintainer-run liveness check for the M5.2 learning-resource catalogue.

This is the *only* code in the repository permitted to fetch a catalogue URL, and it only runs
when a maintainer invokes it with an explicit flag. Nothing in the request path, no background
job and no test may call it: the application never reaches out to a third-party site on a
student's behalf, which is why `app/world/capabilities.py` still declares world retrieval of
learning resources unsupported.

Two gates, both deliberate:

  * `--confirm-outbound-requests` must be passed, or the script exits without touching the
    network. Running it by accident -- from a shell history, a scheduler, or a copied command
    -- therefore does nothing.
  * `--apply` must be passed to write anything. Without it the script reports what it would
    change and leaves the catalogue exactly as it found it.

Usage
-----
    python -m scripts.reverify_learning_resources --confirm-outbound-requests
    python -m scripts.reverify_learning_resources --confirm-outbound-requests --apply
    python -m scripts.reverify_learning_resources --confirm-outbound-requests --host docs.python.org

What it will and will not conclude
----------------------------------
A 2xx answer that is still attributable to the publisher the row names is the only thing that
sets `link_checked`. "Attributable" means the fetch either stayed on the curated host, or landed
on another reviewed host naming the *same* publisher -- see `classify_redirect` in
`app/services/resource_verification.py` for why that second case cannot be reached by anyone who
does not already have a host on the allowlist.

A redirect that lands on a host outside the reviewed allowlist is never followed to a conclusion
of "fine": it is reported as suspicious and, with `--apply`, the row is deactivated. That is
the case this script mainly exists to catch -- a documentation path that quietly becomes a
parked domain or an unrelated marketing page is exactly the link a student should not be sent
to, and it is indistinguishable from a healthy one without fetching it.

Three outcomes deliberately write nothing at all, because none of them is evidence about the
page itself:

  * A network failure is NOT a dead link. A timeout says something about the network between
    here and there, not about the resource.
  * A 401, 403 or 429 is NOT a dead link. It says the publisher refuses *automated* clients; a
    person opening the same URL in a browser may find it perfectly healthy. These are listed
    under MANUAL REVIEW REQUIRED for a human to open.
  * A landing on a different *reviewed* publisher, or on a destination whose host cannot be
    read, is a curation question rather than a liveness one, so it is never resolved
    automatically in either direction.

Nothing here claims a resource is good, current, still offered or still free. Reachability is
the only property this script can establish, and it is the only one it reports.
"""

import argparse
import datetime
import sys
from typing import List, Optional, Tuple

from sqlalchemy import select

from app.database.session import SessionLocal
from app.models.learning_resource import (
    VERIFICATION_INACTIVE,
    VERIFICATION_LINK_CHECKED,
    VERIFICATION_SOURCE_MAINTAINER_CHECK,
    LearningResource,
)
from app.services import resource_verification

#: Generous enough for a slow documentation site, short enough that a full pass over the
#: catalogue finishes in a coffee break.
REQUEST_TIMEOUT_SECONDS = 15.0
#: A plain, honest identifier. No student data, no contact details, no project identifiers --
#: the catalogue is public reference material and the request says nothing about who asked.
USER_AGENT = "TalvioraLearningResourceChecker/1.0 (+link-verification)"

#: Reachable and attributable to the publisher we curated. The only outcome that sets
#: `link_checked`.
OUTCOME_ALIVE = "alive"
#: The reviewed host answered, and said the page is not there. The only outcome besides a
#: hijacked redirect that deactivates a row.
OUTCOME_GONE = "gone"
#: Landed somewhere nobody reviewed. The case this script mainly exists to catch.
OUTCOME_OFF_ALLOWLIST = "redirected_off_allowlist"
#: The network between here and there failed. Says nothing about the resource; retry later.
OUTCOME_UNREACHABLE = "unreachable"
#: The publisher refused an automated client (401/403/429). This is a fact about *us*, not about
#: the page -- a human opening it in a browser may well find it perfectly healthy. Never
#: deactivated, never marked checked, always surfaced for a person to look at.
OUTCOME_ACCESS_RESTRICTED = "access_restricted"
#: Reachable, but landed somewhere a person should look at before we call it verified: a
#: different reviewed publisher, or a destination whose host could not be read.
OUTCOME_REVIEW_REQUIRED = "review_required"

#: Outcomes that mean "a human must look at this", as opposed to "retry later" or "decided".
MANUAL_REVIEW_OUTCOMES = (OUTCOME_ACCESS_RESTRICTED, OUTCOME_REVIEW_REQUIRED)

#: Outcomes that, with --apply, write to the row. Everything else leaves the catalogue alone.
_OUTCOMES_THAT_WRITE = (OUTCOME_ALIVE, OUTCOME_GONE, OUTCOME_OFF_ALLOWLIST)


def _check(client, resource: LearningResource) -> Tuple[str, str]:
    """Fetch one resource. Returns (outcome, human-readable detail)."""
    try:
        # GET rather than HEAD: documentation hosts commonly answer HEAD with 403 or 405 while
        # serving the page perfectly well, which would manufacture dead links out of live ones.
        response = client.get(resource.url, follow_redirects=True)
    except Exception as exc:  # noqa: BLE001 -- any transport failure is the same verdict here
        return OUTCOME_UNREACHABLE, f"{type(exc).__name__}: {exc}"

    # Where it landed is decided before what it answered, and deliberately so: a hijacked
    # redirect must not be able to hide behind a 403 from the host that hijacked it.
    disposition, detail = resource_verification.classify_redirect(resource.url_host, str(response.url))

    if disposition == resource_verification.REDIRECT_OFF_ALLOWLIST:
        return OUTCOME_OFF_ALLOWLIST, f"HTTP {response.status_code}, {detail}"
    if disposition in (
        resource_verification.REDIRECT_CROSS_PUBLISHER,
        resource_verification.REDIRECT_UNREADABLE,
    ):
        # Reviewed, but not by the publisher this row claims. That is a curation question, not a
        # liveness one, so it is never resolved automatically in either direction.
        return OUTCOME_REVIEW_REQUIRED, f"HTTP {response.status_code}, {detail}"

    # Same host, or the same publisher reorganising its own site. Both are attributable to the
    # publisher the row names, so the status code now decides.
    if 200 <= response.status_code < 300:
        return OUTCOME_ALIVE, f"HTTP {response.status_code}, {detail}"
    if response.status_code in (401, 403, 429):
        # A paywall, a bot wall or a rate limit is not evidence the page is gone.
        return (
            OUTCOME_ACCESS_RESTRICTED,
            f"HTTP {response.status_code} (automated access refused, not a dead link); {detail}",
        )
    return OUTCOME_GONE, f"HTTP {response.status_code}; {detail}"


def run(
    *,
    apply_changes: bool,
    host: Optional[str],
    limit: Optional[int],
    session=None,
    transport=None,
) -> int:
    """Check the catalogue and, with `apply_changes`, record the verdicts.

    `session` and `transport` exist for the test suite: they let it drive this function against a
    throwaway database and a mocked HTTP transport, so CI never depends on a live third-party
    site. Both default to None, which is exactly the production path -- a real `SessionLocal()`
    and httpx's own default transport.
    """
    try:
        import httpx
    except ImportError:  # pragma: no cover - httpx is a declared dependency
        print("httpx is required for link verification.", file=sys.stderr)
        return 2

    owns_session = session is None
    session = SessionLocal() if owns_session else session
    try:
        query = select(LearningResource).order_by(LearningResource.id)
        if host:
            query = query.where(LearningResource.url_host == host)
        resources: List[LearningResource] = list(session.execute(query).scalars())
        if limit is not None:
            resources = resources[:limit]

        if not resources:
            print("No resources matched.")
            return 0

        print(f"Checking {len(resources)} resource(s). apply={apply_changes}")
        counts = {
            OUTCOME_ALIVE: 0,
            OUTCOME_GONE: 0,
            OUTCOME_OFF_ALLOWLIST: 0,
            OUTCOME_UNREACHABLE: 0,
            OUTCOME_ACCESS_RESTRICTED: 0,
            OUTCOME_REVIEW_REQUIRED: 0,
        }
        needs_review: List[Tuple[str, int, str, str]] = []
        checked_at = datetime.datetime.now(datetime.timezone.utc)

        with httpx.Client(
            timeout=REQUEST_TIMEOUT_SECONDS,
            headers={"User-Agent": USER_AGENT},
            transport=transport,
        ) as client:
            for resource in resources:
                outcome, detail = _check(client, resource)
                counts[outcome] += 1
                print(f"  [{outcome:24}] #{resource.id} {resource.title} -- {detail}")
                if outcome in MANUAL_REVIEW_OUTCOMES:
                    needs_review.append((outcome, resource.id, resource.url, detail))

                if not apply_changes:
                    continue

                if outcome == OUTCOME_ALIVE:
                    resource.verification_status = VERIFICATION_LINK_CHECKED
                    resource.verification_source = VERIFICATION_SOURCE_MAINTAINER_CHECK
                    resource.last_verified_at = checked_at
                elif outcome in (OUTCOME_GONE, OUTCOME_OFF_ALLOWLIST):
                    resource.verification_status = VERIFICATION_INACTIVE
                    resource.verification_source = VERIFICATION_SOURCE_MAINTAINER_CHECK
                    resource.last_verified_at = checked_at
                    # Deactivated rather than deleted: a student's progress row keeps pointing
                    # at something that still explains what they were working on.
                    resource.is_active = False
                # UNREACHABLE, ACCESS_RESTRICTED and REVIEW_REQUIRED deliberately change nothing.
                # Leaving the row `curated` is the honest record: the publisher was reviewed and
                # the URL validated offline, and nobody has fetched it successfully. Writing
                # `inactive` here would be claiming a page is gone on the strength of a bot wall.

        if apply_changes:
            session.commit()
            print("Applied.")
        else:
            print("Dry run -- nothing was written. Re-run with --apply to record these results.")

        print(
            "Summary: "
            + ", ".join(f"{name}={count}" for name, count in counts.items())
        )

        if needs_review:
            # Printed after the summary so it is the last thing a maintainer sees, and listed
            # explicitly rather than left for someone to grep out of the per-row log.
            print(f"\nMANUAL REVIEW REQUIRED ({len(needs_review)}):")
            for outcome, resource_id, url, detail in needs_review:
                print(f"  #{resource_id} [{outcome}] {url}\n      {detail}")
            print(
                "  These rows were left exactly as they were found. Open each in a browser: a "
                "refused automated request is not evidence the page is gone, and a reviewed "
                "publisher that is not the curated one is a curation decision, not a liveness one."
            )

        return 0
    except BaseException:
        # Nothing is half-written. The loop stages every change in the session and commits once,
        # so an interruption anywhere above must discard the lot rather than leave part of the
        # catalogue claiming it was checked in a pass that never finished.
        session.rollback()
        raise
    finally:
        if owns_session:
            session.close()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify that curated learning-resource links are still reachable.",
    )
    parser.add_argument(
        "--confirm-outbound-requests",
        action="store_true",
        help="Required. Without it no request is made, so the script cannot run by accident.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write the results. Omit for a dry run that changes nothing.",
    )
    parser.add_argument("--host", help="Only check resources published on this exact host.")
    parser.add_argument("--limit", type=int, help="Check at most this many resources.")
    args = parser.parse_args(argv)

    if not args.confirm_outbound_requests:
        print(
            "Refusing to run: this script makes outbound HTTP requests to third-party sites.\n"
            "Pass --confirm-outbound-requests to proceed, and --apply to record the results.",
            file=sys.stderr,
        )
        return 2

    return run(apply_changes=args.apply, host=args.host, limit=args.limit)


if __name__ == "__main__":  # pragma: no cover - entry point
    raise SystemExit(main())
