"""M5.2 -- deterministic, offline verification of a learning resource's URL.

Everything in this module runs without touching the network. That is the point: the platform
is not authorised to make arbitrary outbound requests to third-party sites, so the checks that
run on every write and every seed are the ones that can be made honestly offline -- shape,
scheme, and whether the host is one a reviewer has actually approved.

Liveness is the one check that cannot be done here. It lives in
`scripts/reverify_learning_resources.py`, runs only when a maintainer invokes it, and is the
only thing permitted to set `verification_status='link_checked'`. See the docstring of
`app/models/learning_resource.py` for why the two are kept apart.

Why an exact-host allowlist rather than a pattern
-------------------------------------------------
Subdomain wildcards are how link allowlists leak: `*.github.io` admits every user page on
GitHub, `*.medium.com` every writer. Each host below was approved individually, so a new
publisher is a reviewed change to this list and not an accident of pattern matching.
"""

import ipaddress
import re
from typing import Dict, Optional, Tuple
from urllib.parse import urlsplit

#: Longest URL the `learning_resources.url` column can hold. Checked here so an over-long URL
#: is a clear validation error rather than a database error, and silently truncated nowhere.
MAX_URL_LENGTH = 500

#: Host tiers, in the order M5.2 prefers them when two resources are otherwise equal.
#: `official_docs` is first because a technology's own documentation is the one source that
#: cannot be out of date about itself.
TIER_OFFICIAL_DOCS = "official_docs"
TIER_LEARNING_PLATFORM = "learning_platform"
TIER_PRACTICE_PLATFORM = "practice_platform"
TIER_ORDER = (TIER_OFFICIAL_DOCS, TIER_LEARNING_PLATFORM, TIER_PRACTICE_PLATFORM)

#: Reviewed hosts. Exact match only -- no subdomain wildcards, no patterns.
#:
#: Each entry is (tier, publisher-as-a-student-would-name-it). The publisher string is what the
#: catalogue shows next to a title, so it is deliberately a recognisable name rather than a
#: legal entity.
HOST_ALLOWLIST: Dict[str, Tuple[str, str]] = {
    # -- official project and vendor documentation
    "docs.python.org": (TIER_OFFICIAL_DOCS, "Python"),
    "developer.mozilla.org": (TIER_OFFICIAL_DOCS, "MDN"),
    "www.postgresql.org": (TIER_OFFICIAL_DOCS, "PostgreSQL"),
    "docs.docker.com": (TIER_OFFICIAL_DOCS, "Docker"),
    "kubernetes.io": (TIER_OFFICIAL_DOCS, "Kubernetes"),
    "docs.github.com": (TIER_OFFICIAL_DOCS, "GitHub"),
    "git-scm.com": (TIER_OFFICIAL_DOCS, "Git"),
    "docs.oracle.com": (TIER_OFFICIAL_DOCS, "Oracle"),
    "kotlinlang.org": (TIER_OFFICIAL_DOCS, "Kotlin"),
    "developer.android.com": (TIER_OFFICIAL_DOCS, "Android Developers"),
    "go.dev": (TIER_OFFICIAL_DOCS, "Go"),
    "learn.microsoft.com": (TIER_OFFICIAL_DOCS, "Microsoft Learn"),
    "support.microsoft.com": (TIER_OFFICIAL_DOCS, "Microsoft Support"),
    "cloud.google.com": (TIER_OFFICIAL_DOCS, "Google Cloud"),
    # Google moved its Cloud documentation onto its own host; `cloud.google.com/docs` now answers
    # 200 and redirects here. Reviewed and added as its own exact entry -- NOT as a pattern -- so
    # that `classify_redirect` can recognise the move as one publisher reorganising its own site
    # rather than a hijack. The identical publisher string below is what makes that work; it is
    # load-bearing, not cosmetic.
    "docs.cloud.google.com": (TIER_OFFICIAL_DOCS, "Google Cloud"),
    "docs.aws.amazon.com": (TIER_OFFICIAL_DOCS, "AWS"),
    "developer.hashicorp.com": (TIER_OFFICIAL_DOCS, "HashiCorp"),
    "scikit-learn.org": (TIER_OFFICIAL_DOCS, "scikit-learn"),
    "pytorch.org": (TIER_OFFICIAL_DOCS, "PyTorch"),
    "pandas.pydata.org": (TIER_OFFICIAL_DOCS, "pandas"),
    "numpy.org": (TIER_OFFICIAL_DOCS, "NumPy"),
    "spark.apache.org": (TIER_OFFICIAL_DOCS, "Apache Spark"),
    "airflow.apache.org": (TIER_OFFICIAL_DOCS, "Apache Airflow"),
    "docs.pytest.org": (TIER_OFFICIAL_DOCS, "pytest"),
    "fastapi.tiangolo.com": (TIER_OFFICIAL_DOCS, "FastAPI"),
    "www.gnu.org": (TIER_OFFICIAL_DOCS, "GNU"),
    "man7.org": (TIER_OFFICIAL_DOCS, "Linux man-pages"),
    "owasp.org": (TIER_OFFICIAL_DOCS, "OWASP"),
    "cheatsheetseries.owasp.org": (TIER_OFFICIAL_DOCS, "OWASP"),
    "www.selenium.dev": (TIER_OFFICIAL_DOCS, "Selenium"),
    "react.dev": (TIER_OFFICIAL_DOCS, "React"),
    "help.figma.com": (TIER_OFFICIAL_DOCS, "Figma"),
    "m3.material.io": (TIER_OFFICIAL_DOCS, "Material Design"),
    "developer.apple.com": (TIER_OFFICIAL_DOCS, "Apple Developer"),
    "www.w3.org": (TIER_OFFICIAL_DOCS, "W3C"),
    # -- established educational publishers
    "developers.google.com": (TIER_LEARNING_PLATFORM, "Google for Developers"),
    "web.dev": (TIER_LEARNING_PLATFORM, "web.dev"),
    "www.khanacademy.org": (TIER_LEARNING_PLATFORM, "Khan Academy"),
    "cs50.harvard.edu": (TIER_LEARNING_PLATFORM, "Harvard CS50"),
    "pages.cs.wisc.edu": (TIER_LEARNING_PLATFORM, "University of Wisconsin-Madison"),
    "www.cloudflare.com": (TIER_LEARNING_PLATFORM, "Cloudflare Learning Center"),
    "martinfowler.com": (TIER_LEARNING_PLATFORM, "Martin Fowler"),
    "www.nngroup.com": (TIER_LEARNING_PLATFORM, "Nielsen Norman Group"),
    # M5.3-E. Added for the product-management skills M5.2 left with no resource at all:
    # Atlassian publishes the canonical, free guides for product requirements documents and
    # user stories, which is exactly the "linkable syllabus" M5.2 concluded did not exist for
    # requirements analysis. Same bar as Cloudflare Learning Center and Nielsen Norman Group
    # above: a vendor writing authoritatively about its own practice, free to read, stable URL.
    "www.atlassian.com": (TIER_LEARNING_PLATFORM, "Atlassian"),
    # -- practice and exercise platforms
    "leetcode.com": (TIER_PRACTICE_PLATFORM, "LeetCode"),
    "www.hackerrank.com": (TIER_PRACTICE_PLATFORM, "HackerRank"),
    "cses.fi": (TIER_PRACTICE_PLATFORM, "CSES Problem Set"),
    "portswigger.net": (TIER_PRACTICE_PLATFORM, "PortSwigger Web Security Academy"),
    "www.sql-practice.com": (TIER_PRACTICE_PLATFORM, "SQL Practice"),
}

#: Control characters and whitespace have no business in a stored URL: they are how a display
#: string is made to disagree with the destination it actually resolves to.
_FORBIDDEN_CHARS = re.compile(r"[\s\x00-\x1f\x7f]")


class ResourceUrlRejected(ValueError):
    """A URL that must not be stored or shown to a student, with the reason why."""


def host_of(url: str) -> Optional[str]:
    """The lower-cased host of a URL, or None when it has none that can be read."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if not parsed.hostname:
        return None
    return parsed.hostname.lower()


def validate_url(url: str) -> str:
    """Return the validated host, or raise `ResourceUrlRejected` naming the first failure.

    Every rejection below describes a URL that is either unsafe to show a student or
    impossible to attribute to an approved publisher. None of them involve a network request.
    """
    if not url or not isinstance(url, str):
        raise ResourceUrlRejected("A resource URL is required.")
    if len(url) > MAX_URL_LENGTH:
        raise ResourceUrlRejected(f"URL exceeds {MAX_URL_LENGTH} characters: {len(url)}.")
    if _FORBIDDEN_CHARS.search(url):
        raise ResourceUrlRejected("URL contains whitespace or control characters.")

    try:
        parsed = urlsplit(url)
    except ValueError as exc:  # malformed IPv6 literals and similar
        raise ResourceUrlRejected(f"URL could not be parsed: {exc}") from exc

    if parsed.scheme != "https":
        # http:// is rejected rather than upgraded. Upgrading would mean storing a URL nobody
        # curated and presenting it as the one that was reviewed.
        raise ResourceUrlRejected(f"Only https URLs are allowed; got {parsed.scheme or 'no'} scheme.")
    if parsed.username or parsed.password:
        raise ResourceUrlRejected("URL must not carry credentials.")

    host = parsed.hostname
    if not host:
        raise ResourceUrlRejected("URL has no host.")
    host = host.lower()

    if parsed.port is not None:
        # A non-default port on a documentation host is a redirector or a dev server, never
        # the published page a student was meant to read.
        raise ResourceUrlRejected("URL must not specify a port.")

    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ResourceUrlRejected("URL host must be a domain name, not an IP address.")

    if host not in HOST_ALLOWLIST:
        raise ResourceUrlRejected(
            f"Host {host!r} is not on the reviewed publisher allowlist. Adding a publisher is a "
            "reviewed change to app/services/resource_verification.py, not a data entry."
        )

    return host


def tier_of(host: str) -> str:
    """The reviewed tier of an allowlisted host. Raises for anything not on the list."""
    try:
        return HOST_ALLOWLIST[host][0]
    except KeyError as exc:
        raise ResourceUrlRejected(f"Host {host!r} is not on the reviewed publisher allowlist.") from exc


def publisher_of(host: str) -> str:
    """The display name approved for an allowlisted host."""
    try:
        return HOST_ALLOWLIST[host][1]
    except KeyError as exc:
        raise ResourceUrlRejected(f"Host {host!r} is not on the reviewed publisher allowlist.") from exc


def tier_rank(host: str) -> int:
    """Sort key for publisher preference: lower is preferred. Unknown hosts sort last."""
    try:
        return TIER_ORDER.index(tier_of(host))
    except ResourceUrlRejected:
        return len(TIER_ORDER)


def is_official_documentation(host: str) -> bool:
    """Whether a host is a technology's own documentation.

    The UI uses this for the "official source" label, which is a claim about *provenance* and
    says nothing about whether the page was reachable today.
    """
    return HOST_ALLOWLIST.get(host, (None, None))[0] == TIER_OFFICIAL_DOCS


def allowlisted_hosts() -> Tuple[str, ...]:
    """Every reviewed host, for audit and for the migration's own self-check."""
    return tuple(sorted(HOST_ALLOWLIST))


#: Where a fetch actually landed, relative to the host that was curated. Offline and exact: the
#: caller supplies the final URL it already observed, and nothing here touches the network.
#:
#: The distinction these exist to draw is the one that broke in M7: a publisher reorganising its
#: own documentation onto a sibling host is not the same event as a curated path decaying into a
#: parked domain, even though both present as "200 from a host that is not the one we curated".
REDIRECT_SAME_HOST = "same_host"
REDIRECT_PUBLISHER_MIGRATION = "publisher_migration"
REDIRECT_CROSS_PUBLISHER = "cross_publisher"
REDIRECT_OFF_ALLOWLIST = "off_allowlist"
REDIRECT_UNREADABLE = "unreadable_destination"


def classify_redirect(origin_host: str, final_url: str) -> Tuple[str, str]:
    """Classify where a fetch landed. Returns (disposition, human-readable detail).

    `origin_host` is the reviewed host the resource was curated on; `final_url` is the URL the
    client ended on after following redirects.

    `origin_host` is named by the row being checked, not by this module, so it is *not* assumed
    to be reviewed. Every disposition that means "this is fine" requires the final host to be a
    key in `HOST_ALLOWLIST`, including `same_host`.

    Three properties are deliberate and must not be relaxed:

      * Host comparison is **exact**, never substring or suffix matching. `docs.python.org` and
        `docs.python.org.evil.test` share a prefix and nothing else; a suffix test would admit
        `evil-docs.python.org`. Both are rejected here because neither string is a key in
        `HOST_ALLOWLIST`.
      * `publisher_migration` requires *both* hosts to be individually reviewed entries that name
        the *same* publisher. An attacker cannot reach that verdict by controlling a hostname:
        they would have to get their host added to the allowlist, which is a reviewed code change.
        So this widens classification without widening trust.
      * `same_host` is a statement about *movement*, not about trust, so it is gated on
        membership too. A row whose host has been de-listed since it was seeded must not be able
        to certify itself by simply not redirecting anywhere.
    """
    final_host = host_of(final_url)
    if not final_host:
        return REDIRECT_UNREADABLE, f"no host could be read from {final_url!r}"

    if final_host == origin_host:
        # Not moving is not the same as being trustworthy. Membership is checked even here,
        # because a row can sit on a host the allowlist no longer vouches for -- a host removed
        # after review keeps its already-seeded rows, and those rows keep being checked. Deciding
        # `same_host` before this test would let such a row certify itself purely by staying put,
        # which is weaker than reporting any unreviewed final host as suspicious.
        if final_host not in HOST_ALLOWLIST:
            return (
                REDIRECT_OFF_ALLOWLIST,
                f"stayed on {final_host}, which is not a reviewed publisher",
            )
        return REDIRECT_SAME_HOST, f"stayed on {final_host}"

    if final_host not in HOST_ALLOWLIST:
        return (
            REDIRECT_OFF_ALLOWLIST,
            f"left {origin_host} for {final_host}, which is not a reviewed publisher",
        )

    # Both hosts are reviewed entries from here on.
    origin_publisher = HOST_ALLOWLIST.get(origin_host, (None, None))[1]
    final_publisher = HOST_ALLOWLIST[final_host][1]
    if origin_publisher is not None and origin_publisher == final_publisher:
        return (
            REDIRECT_PUBLISHER_MIGRATION,
            f"{final_publisher} moved this page from {origin_host} to {final_host}",
        )

    return (
        REDIRECT_CROSS_PUBLISHER,
        f"left {origin_host} for {final_host}: reviewed, but published by "
        f"{final_publisher!r} rather than {origin_publisher!r}",
    )
