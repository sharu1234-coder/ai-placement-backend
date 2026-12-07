"""Bounded, isolated PDF text extraction for untrusted student uploads.

Three independent protections, each closing a different way an uploaded PDF could cost far
more than a 1-3 page resume should:

* a page-count ceiling, checked before any page is read;
* a document-wide extracted-text ceiling, checked while accumulating (never after the fact);
* a wall-clock budget enforced by running the actual PyMuPDF parse in a child process that is
  killed outright if it overruns, rather than by cancelling a coroutine or joining a thread.

That last point is deliberate and worth being explicit about. `extract_fitz_document` below is
synchronous C-extension code with no cooperative cancellation point in it anywhere, so a
thread-based or asyncio-based timeout can detect that it overran but cannot stop it: the thread
keeps running, still holding whatever memory it already allocated, until it finishes on its own.
app/ai/retry.py's `AIOperationBudget` documents hitting exactly this wall on the AI call path
("a thread that is never scheduled cannot raise one either... no in-process budget can fix
that") and settled for bounding the *next* call rather than the current one. A parser has no
socket to put a timeout on, so there is no equivalent partial mitigation here -- a subprocess is
the one mechanism in CPython that can be unconditionally terminated, which is why one is used
for this specific step and not reached for anywhere else in this codebase.

What this does NOT guarantee: a hard memory ceiling *while the subprocess is running*. Killing it
reclaims everything once it is killed, and the page/text ceilings bound how much legitimate work
there is to do, but there is no OS-level memory limit (e.g. an rlimit or cgroup) applied to the
child while it runs -- see the Phase R1 report for why that is out of scope here (platform
portability: this runs in CI and in local dev on Windows, where POSIX rlimits don't exist).
"""

import logging
import multiprocessing as mp
import threading
from multiprocessing.connection import Connection
from typing import Iterable, Optional, Protocol

from app.core.config import settings

logger = logging.getLogger(__name__)


class ResumeParsingError(Exception):
    """Base class for every way the bounded parser refuses or fails to produce text.

    Every message here is written to be API-response-safe on its own: no file path, no
    parser traceback, no extracted resume text. Callers that want a different user-facing
    message are free to catch a specific subclass and write their own.
    """


class ResumePageLimitExceeded(ResumeParsingError):
    def __init__(self, page_count: int, max_pages: int) -> None:
        super().__init__(
            f"This PDF has {page_count} pages, which is more than the {max_pages}-page limit."
        )
        self.page_count = page_count
        self.max_pages = max_pages


class ResumeTextLimitExceeded(ResumeParsingError):
    def __init__(self, max_chars: int) -> None:
        super().__init__(
            f"This PDF's extracted text exceeds the {max_chars}-character limit."
        )
        self.max_chars = max_chars


class ResumeParsingTimeout(ResumeParsingError):
    def __init__(self, timeout_seconds: float) -> None:
        super().__init__(f"PDF parsing exceeded the {timeout_seconds:.0f}s budget.")
        self.timeout_seconds = timeout_seconds


class ResumeEncryptedPdf(ResumeParsingError):
    def __init__(self) -> None:
        super().__init__("This PDF is password-protected and cannot be analysed.")


class _Page(Protocol):
    def get_text(self) -> str: ...


class _Document(Protocol):
    page_count: int

    def __iter__(self) -> Iterable[_Page]: ...


def extract_fitz_document(doc: _Document, *, max_pages: int, max_chars: int) -> str:
    """The actual bound-enforcing extraction, given an already-open document.

    Deliberately takes any duck-typed object with `.page_count` and page iteration yielding
    objects with `.get_text()` -- not specifically `fitz.Document` -- so the page/text
    boundary conditions (exactly at the limit, one over) are unit-testable against a plain
    fake document, without paying for a subprocess per test or depending on PyMuPDF's exact
    text-rendering output to land on a precise character count. The real caller below always
    passes a real `fitz.Document`; this function does not know or care.

    The text ceiling is checked after every page, not once at the end, so a document that
    would blow the budget never has its full text held in memory at once -- the running total
    stops growing the moment it would exceed the bound.
    """
    if doc.page_count > max_pages:
        raise ResumePageLimitExceeded(doc.page_count, max_pages)

    parts = []
    total = 0
    for page in doc:
        text = page.get_text()
        total += len(text)
        if total > max_chars:
            raise ResumeTextLimitExceeded(max_chars)
        parts.append(text)
    return "\n".join(parts)


def _worker(file_bytes: bytes, max_pages: int, max_chars: int, conn: Connection) -> None:
    """Runs in the child process. Sends exactly one `(kind, payload)` tuple, then exits.

    Only plain strings and ints cross the pipe -- never an exception object -- so there is
    nothing here that depends on an exception class being picklable, and nothing that could
    carry a traceback (with its local variables, which may include file bytes) back to the
    parent.
    """
    import fitz  # imported inside the child: spawn re-imports this module fresh anyway

    try:
        with fitz.open(stream=file_bytes, filetype="pdf") as doc:
            if doc.needs_pass:
                conn.send(("encrypted", None))
                return
            text = extract_fitz_document(doc, max_pages=max_pages, max_chars=max_chars)
        conn.send(("ok", text))
    except ResumePageLimitExceeded as exc:
        conn.send(("page_limit", (exc.page_count, exc.max_pages)))
    except ResumeTextLimitExceeded as exc:
        conn.send(("text_limit", exc.max_chars))
    except Exception as exc:  # noqa: BLE001 -- intentionally broad: this boundary must never
        # propagate an unhandled exception out of the child with no result sent at all, which
        # is indistinguishable from a crash to the parent and would be reported as one anyway.
        logger.warning("resume PDF parse failed in subprocess: %s", type(exc).__name__)
        conn.send(("error", None))
    finally:
        conn.close()


# Bounded concurrency for the whole process: at most this many parser subprocesses alive at
# once, system-wide. A BoundedSemaphore (not a plain Semaphore) so a programming error that
# released one extra would raise immediately instead of silently widening the bound forever.
# Tests that need a different bound monkeypatch this object directly rather than `settings`,
# since it is constructed once at import time.
_PARSE_SEMAPHORE = threading.BoundedSemaphore(settings.resume_parse_max_concurrency)


def _terminate(process: "mp.process.BaseProcess") -> None:
    """Make sure the child is gone before returning, escalating if it ignores SIGTERM."""
    if not process.is_alive():
        process.join(timeout=5)
        return
    process.terminate()
    process.join(timeout=5)
    if process.is_alive():
        logger.warning("resume PDF parser subprocess ignored terminate(); killing it")
        process.kill()
        process.join(timeout=5)


def parse_pdf_bounded(
    file_bytes: bytes,
    *,
    max_pages: Optional[int] = None,
    max_chars: Optional[int] = None,
    timeout_seconds: Optional[float] = None,
) -> str:
    """Extract a PDF's text, bounded by page count, extracted-text size, and wall clock.

    Runs the real parse in an isolated subprocess (see the module docstring for why) and
    blocks the calling thread until it finishes, fails, or is killed for overrunning its
    budget. Safe to call from a threadpool worker -- it does no asyncio of its own.
    """
    max_pages = settings.resume_max_pdf_pages if max_pages is None else max_pages
    max_chars = settings.resume_max_extracted_text_chars if max_chars is None else max_chars
    timeout_seconds = (
        settings.resume_parse_timeout_seconds if timeout_seconds is None else timeout_seconds
    )

    with _PARSE_SEMAPHORE:
        ctx = mp.get_context("spawn")
        parent_conn, child_conn = ctx.Pipe(duplex=False)
        process = ctx.Process(
            target=_worker, args=(file_bytes, max_pages, max_chars, child_conn), daemon=True
        )
        process.start()
        # The parent never reads from its own copy of the write end; closing it here means
        # the child's close() is what actually releases the pipe, so a crash in the child is
        # visible to poll()/recv() as EOF rather than this handle masking it.
        child_conn.close()

        try:
            if parent_conn.poll(timeout_seconds):
                try:
                    kind, payload = parent_conn.recv()
                except EOFError:
                    kind, payload = "crashed", None
            else:
                kind, payload = "timeout", None
        finally:
            parent_conn.close()
            _terminate(process)

    if kind == "ok":
        return payload
    if kind == "page_limit":
        page_count, max_pages_sent = payload
        raise ResumePageLimitExceeded(page_count, max_pages_sent)
    if kind == "text_limit":
        raise ResumeTextLimitExceeded(payload)
    if kind == "encrypted":
        raise ResumeEncryptedPdf()
    if kind == "timeout":
        logger.warning(
            "resume PDF parse exceeded its %.0fs budget; subprocess terminated", timeout_seconds
        )
        raise ResumeParsingTimeout(timeout_seconds)
    # "error" (handled failure inside the child) or "crashed" (child died without a result,
    # e.g. a native-code fault) -- both are reported identically: something about this PDF
    # could not be parsed, with no detail that could leak a path or a traceback.
    raise ResumeParsingError("Could not read PDF.")
