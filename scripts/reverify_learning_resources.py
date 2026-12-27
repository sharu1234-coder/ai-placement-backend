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
A 2xx answer from the *originally curated host* is the only thing that sets `link_checked`. A
redirect that lands on a host outside the reviewed allowlist is never followed to a conclusion
of "fine": it is reported as suspicious and, with `--apply`, the row is deactivated. That is
the case this script mainly exists to catch -- a documentation path that quietly becomes a
parked domain or an unrelated marketing page is exactly the link a student should not be sent
to, and it is indistinguishable from a healthy one without fetching it.

A network failure is NOT treated as a dead link. A timeout says something about the network
between here and there, not about the resource, so those rows are left untouched and reported.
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

OUTCOME_ALIVE = "alive"
OUTCOME_GONE = "gone"
OUTCOME_OFF_ALLOWLIST = "redirected_off_allowlist"
OUTCOME_UNREACHABLE = "unreachable"


def _check(client, resource: LearningResource) -> Tuple[str, str]:
    """Fetch one resource. Returns (outcome, human-readable detail)."""
    try:
        # GET rather than HEAD: documentation hosts commonly answer HEAD with 403 or 405 while
        # serving the page perfectly well, which would manufacture dead links out of live ones.
        response = client.get(resource.url, follow_redirects=True)
    except Exception as exc:  # noqa: BLE001 -- any transport failure is the same verdict here
        return OUTCOME_UNREACHABLE, f"{type(exc).__name__}: {exc}"

    final_host = resource_verification.host_of(str(response.url)) or ""
    if final_host not in resource_verification.HOST_ALLOWLIST:
        return (
            OUTCOME_OFF_ALLOWLIST,
            f"HTTP {response.status_code}, redirected to {final_host!r} which is not a reviewed publisher",
        )

    if 200 <= response.status_code < 300:
        return OUTCOME_ALIVE, f"HTTP {response.status_code} from {final_host}"
    if response.status_code in (401, 403, 429):
        # A paywall or a rate limit is not evidence the page is gone.
        return OUTCOME_UNREACHABLE, f"HTTP {response.status_code} (access restricted, not a dead link)"
    return OUTCOME_GONE, f"HTTP {response.status_code}"


def run(*, apply_changes: bool, host: Optional[str], limit: Optional[int]) -> int:
    try:
        import httpx
    except ImportError:  # pragma: no cover - httpx is a declared dependency
        print("httpx is required for link verification.", file=sys.stderr)
        return 2

    session = SessionLocal()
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
        counts = {OUTCOME_ALIVE: 0, OUTCOME_GONE: 0, OUTCOME_OFF_ALLOWLIST: 0, OUTCOME_UNREACHABLE: 0}
        checked_at = datetime.datetime.now(datetime.timezone.utc)

        with httpx.Client(timeout=REQUEST_TIMEOUT_SECONDS, headers={"User-Agent": USER_AGENT}) as client:
            for resource in resources:
                outcome, detail = _check(client, resource)
                counts[outcome] += 1
                print(f"  [{outcome:24}] #{resource.id} {resource.title} -- {detail}")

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
                # OUTCOME_UNREACHABLE deliberately changes nothing at all.

        if apply_changes:
            session.commit()
            print("Applied.")
        else:
            print("Dry run -- nothing was written. Re-run with --apply to record these results.")

        print(
            "Summary: "
            + ", ".join(f"{name}={count}" for name, count in counts.items())
        )
        return 0
    finally:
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
