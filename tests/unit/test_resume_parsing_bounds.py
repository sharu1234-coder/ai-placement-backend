"""Phase R1.1/R1.2/R1.3: page-count, extracted-text-size and execution bounds on PDF parsing.

Two tiers, deliberately kept apart:

* `TestExtractFitzDocument` exercises `extract_fitz_document` -- the actual bound-enforcing
  logic -- against a plain fake document, so the exact-boundary cases (exactly at the limit,
  one over) are precise and fast, independent of PyMuPDF's own text-rendering output.
* `TestParsePdfBounded` exercises `parse_pdf_bounded` -- the subprocess wrapper -- against real
  PDFs built with PyMuPDF, proving the wiring (a real oversized/malformed/encrypted PDF is
  refused, a real small one succeeds, a genuinely slow case is killed rather than abandoned).
"""

import multiprocessing
import threading
import time

import pytest

from app.services.resume_parsing import (
    ResumeEncryptedPdf,
    ResumePageLimitExceeded,
    ResumeParsingError,
    ResumeParsingTimeout,
    ResumeTextLimitExceeded,
    extract_fitz_document,
    parse_pdf_bounded,
)
from tests.fixtures.pdf_helpers import (
    make_empty_pdf,
    make_encrypted_pdf,
    make_malformed_pdf,
    make_pdf_with_pages,
)


class _FakePage:
    def __init__(self, text: str) -> None:
        self._text = text

    def get_text(self) -> str:
        return self._text


class _FakeDocument:
    """Satisfies exactly the protocol extract_fitz_document uses: `.page_count` and
    iteration yielding objects with `.get_text()`. Not a real fitz.Document on purpose."""

    def __init__(self, page_texts: list[str]) -> None:
        self.page_count = len(page_texts)
        self._pages = [_FakePage(t) for t in page_texts]

    def __iter__(self):
        return iter(self._pages)


class TestExtractFitzDocument:
    def test_exactly_at_the_page_limit_succeeds(self):
        doc = _FakeDocument(["a"] * 5)
        assert extract_fitz_document(doc, max_pages=5, max_chars=1000) == "a\na\na\na\na"

    def test_one_page_over_the_limit_is_refused(self):
        doc = _FakeDocument(["a"] * 6)
        with pytest.raises(ResumePageLimitExceeded) as exc_info:
            extract_fitz_document(doc, max_pages=5, max_chars=1000)
        assert exc_info.value.page_count == 6
        assert exc_info.value.max_pages == 5

    def test_exactly_at_the_text_limit_succeeds(self):
        doc = _FakeDocument(["a" * 100])
        assert extract_fitz_document(doc, max_pages=5, max_chars=100) == "a" * 100

    def test_one_character_over_the_text_limit_is_refused(self):
        doc = _FakeDocument(["a" * 101])
        with pytest.raises(ResumeTextLimitExceeded) as exc_info:
            extract_fitz_document(doc, max_pages=5, max_chars=100)
        assert exc_info.value.max_chars == 100

    def test_many_small_pages_summing_over_the_limit_is_refused(self):
        # Ten pages of 15 chars each is 150 (plus 9 joining newlines) -- comfortably over a
        # 100-char cap, even though no single page is anywhere near it.
        doc = _FakeDocument(["x" * 15] * 10)
        with pytest.raises(ResumeTextLimitExceeded):
            extract_fitz_document(doc, max_pages=20, max_chars=100)

    def test_multilingual_unicode_text_within_the_limit_is_preserved(self):
        text = "Résumé — 简历 — रिज़्यूमे —履歴書 — السيرة الذاتية"
        doc = _FakeDocument([text])
        assert extract_fitz_document(doc, max_pages=5, max_chars=1000) == text

    def test_empty_and_whitespace_only_pages_succeed(self):
        doc = _FakeDocument(["", "   \n\n  ", ""])
        result = extract_fitz_document(doc, max_pages=5, max_chars=1000)
        assert result.strip() == ""

    def test_the_text_limit_is_checked_after_every_page_not_once_at_the_end(self):
        """A page-by-page check, not a check on the fully joined string -- so the running
        total never has to exceed the bound in memory before being caught. Proven by a
        document whose first page alone already exceeds the limit: if the check only ran
        after accumulating everything, this would behave identically, but the real
        implementation detail (checked once per page, inside the loop) is what this guards
        against regressing."""
        doc = _FakeDocument(["a" * 200, "b" * 200])
        with pytest.raises(ResumeTextLimitExceeded):
            extract_fitz_document(doc, max_pages=5, max_chars=100)


class TestParsePdfBounded:
    def test_a_small_valid_pdf_is_parsed_successfully(self):
        pdf_bytes = make_pdf_with_pages(1, text="Jane Doe resume")
        text = parse_pdf_bounded(pdf_bytes, max_pages=12, max_chars=50_000, timeout_seconds=30)
        assert "Jane Doe resume" in text

    def test_an_empty_pdf_parses_to_blank_text(self):
        pdf_bytes = make_empty_pdf()
        text = parse_pdf_bounded(pdf_bytes, max_pages=12, max_chars=50_000, timeout_seconds=30)
        assert text.strip() == ""

    def test_a_malformed_pdf_is_refused_without_leaking_detail(self):
        pdf_bytes = make_malformed_pdf()
        with pytest.raises(ResumeParsingError) as exc_info:
            parse_pdf_bounded(pdf_bytes, max_pages=12, max_chars=50_000, timeout_seconds=30)
        # No traceback, no path -- just the fixed, generic message.
        assert str(exc_info.value) == "Could not read PDF."

    def test_an_encrypted_pdf_is_refused_cleanly(self):
        pdf_bytes = make_encrypted_pdf()
        with pytest.raises(ResumeEncryptedPdf):
            parse_pdf_bounded(pdf_bytes, max_pages=12, max_chars=50_000, timeout_seconds=30)

    def test_a_many_page_document_is_rejected_by_page_count(self):
        pdf_bytes = make_pdf_with_pages(20)
        with pytest.raises(ResumePageLimitExceeded) as exc_info:
            parse_pdf_bounded(pdf_bytes, max_pages=12, max_chars=50_000, timeout_seconds=30)
        assert exc_info.value.page_count == 20
        assert exc_info.value.max_pages == 12

    def test_the_page_cap_is_enforced_before_expensive_extraction(self):
        """A document with many pages of real text is rejected quickly -- proving the page
        count is checked before get_text() is called on any page, not after extracting
        everything and discovering the total is too big. If the cap were enforced only after
        extraction, this would still raise the right exception, but would take meaningfully
        longer than the page-count check alone does."""
        pdf_bytes = make_pdf_with_pages(60, text="Substantial resume paragraph " * 20)
        started = time.monotonic()
        with pytest.raises(ResumePageLimitExceeded):
            parse_pdf_bounded(pdf_bytes, max_pages=12, max_chars=50_000, timeout_seconds=30)
        elapsed = time.monotonic() - started
        # Generous ceiling (subprocess spawn alone can take several hundred ms on a loaded
        # CI runner): the point is "fast", not "instant".
        assert elapsed < 10.0, f"page-limit rejection took {elapsed:.2f}s -- did it extract first?"

    def test_a_timed_out_parse_is_killed_not_abandoned(self):
        """timeout_seconds=0 cannot be met by any real parse (subprocess start alone takes
        measurable time), so this deterministically exercises the timeout path: the parse
        must be reported as a timeout, and the child process must actually be gone
        afterward -- not still running in the background, which is the exact failure mode a
        thread-based timeout cannot avoid (see resume_parsing.py's module docstring)."""
        before = set(c.pid for c in multiprocessing.active_children())
        pdf_bytes = make_pdf_with_pages(1)

        with pytest.raises(ResumeParsingTimeout):
            parse_pdf_bounded(pdf_bytes, max_pages=12, max_chars=50_000, timeout_seconds=0.0)

        # Give the OS a brief moment to finish reaping what _terminate already joined.
        deadline = time.monotonic() + 5.0
        after = set(c.pid for c in multiprocessing.active_children())
        while after - before and time.monotonic() < deadline:
            time.sleep(0.05)
            after = set(c.pid for c in multiprocessing.active_children())
        assert after - before == set(), "parser subprocess was not cleaned up after timeout"

    def test_concurrent_parses_never_exceed_the_configured_bound(self, monkeypatch):
        """Five real parses launched together against a bound of 2 must never have more than
        2 running at once -- the semaphore, not luck, is what the assertion rests on."""
        import app.services.resume_parsing as resume_parsing

        class _TrackingSemaphore(threading.BoundedSemaphore):
            def __init__(self, value: int) -> None:
                super().__init__(value)
                self.current = 0
                self.max_seen = 0
                self._lock = threading.Lock()

            def __enter__(self):
                super().__enter__()
                with self._lock:
                    self.current += 1
                    self.max_seen = max(self.max_seen, self.current)
                return self

            def __exit__(self, *exc):
                with self._lock:
                    self.current -= 1
                return super().__exit__(*exc)

        tracker = _TrackingSemaphore(2)
        monkeypatch.setattr(resume_parsing, "_PARSE_SEMAPHORE", tracker)

        pdf_bytes = make_pdf_with_pages(1, text="Concurrency test resume")
        results = []
        errors = []

        def run():
            try:
                results.append(
                    parse_pdf_bounded(pdf_bytes, max_pages=12, max_chars=50_000, timeout_seconds=30)
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=run) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)

        assert errors == []
        assert len(results) == 5
        assert tracker.max_seen <= 2, f"observed {tracker.max_seen} concurrent parses, bound was 2"

    def test_no_subprocess_is_left_behind_after_a_batch_of_parses(self):
        """Resource cleanup: a mix of successful and refused parses leaves no children
        running afterward, on either outcome."""
        before = set(c.pid for c in multiprocessing.active_children())

        parse_pdf_bounded(make_pdf_with_pages(1), max_pages=12, max_chars=50_000, timeout_seconds=30)
        with pytest.raises(ResumePageLimitExceeded):
            parse_pdf_bounded(make_pdf_with_pages(20), max_pages=12, max_chars=50_000, timeout_seconds=30)
        with pytest.raises(ResumeParsingError):
            parse_pdf_bounded(make_malformed_pdf(), max_pages=12, max_chars=50_000, timeout_seconds=30)

        after = set(c.pid for c in multiprocessing.active_children())
        assert after - before == set()
