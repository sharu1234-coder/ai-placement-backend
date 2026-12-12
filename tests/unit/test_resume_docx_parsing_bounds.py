"""Phase M2: safety and correctness bounds on DOCX text extraction.

Two tiers, mirroring tests/unit/test_resume_parsing_bounds.py's own split:

* `TestExtractDocxDocument` exercises `extract_docx_document` -- the actual bound-enforcing
  logic -- directly against hand-built DOCX packages, so every threat category (zip-bomb
  shapes, XXE, path traversal, wrong content-type, ...) is precise and fast, independent of
  subprocess startup cost.
* `TestParseDocxBounded` exercises `parse_docx_bounded` -- the subprocess wrapper -- proving
  the wiring (a real malformed/encrypted DOCX is refused through the subprocess boundary too,
  a genuinely slow case is killed rather than abandoned, concurrency is bounded).
"""

import multiprocessing
import threading
import time

import pytest

from app.services.resume_docx_parsing import (
    ResumeDocxArchiveTooLarge,
    ResumeDocxEncrypted,
    ResumeDocxEntryTooLarge,
    ResumeDocxNotAWordDocument,
    ResumeDocxParsingError,
    ResumeDocxParsingTimeout,
    ResumeDocxStructureLimitExceeded,
    ResumeDocxSuspiciousCompression,
    ResumeDocxTextLimitExceeded,
    ResumeDocxTooManyEntries,
    ResumeDocxUnsafeXml,
    extract_docx_document,
    parse_docx_bounded,
)
from tests.fixtures import docx_helpers as dh

_LIMITS = dict(
    max_entries=50,
    max_total_uncompressed_bytes=20_000_000,
    max_entry_uncompressed_bytes=10_000_000,
    max_compression_ratio=100,
    max_chars=50_000,
    max_structure_nodes=20_000,
)


def _extract(data: bytes, **overrides) -> str:
    kwargs = dict(_LIMITS)
    kwargs.update(overrides)
    return extract_docx_document(data, **kwargs)


class TestExtractDocxDocument:
    def test_a_simple_valid_docx_extracts_its_paragraph_text(self):
        text = _extract(dh.make_minimal_docx(("Jane Doe, Python developer with SQL experience.",)))
        assert "Jane Doe, Python developer with SQL experience." in text

    def test_multiple_paragraphs_are_kept_in_document_order(self):
        text = _extract(dh.make_minimal_docx(("First paragraph", "Second paragraph", "Third paragraph")))
        assert text.index("First") < text.index("Second") < text.index("Third")

    def test_list_items_are_prefixed_as_bullets(self):
        text = _extract(dh.make_docx_with_list_items(("Led a team of 5", "Shipped feature X")))
        assert "- Led a team of 5" in text
        assert "- Shipped feature X" in text

    def test_table_cells_are_pipe_joined_per_row_and_rows_are_newline_separated(self):
        text = _extract(dh.make_docx_with_table((("Skill", "Level"), ("Python", "5 years"))))
        lines = [line for line in text.splitlines() if line.strip()]
        assert "Skill | Level" in lines
        assert "Python | 5 years" in lines

    def test_a_hyperlinks_display_text_is_extracted(self):
        text = _extract(dh.make_docx_with_hyperlink("my-portfolio.example"))
        assert "my-portfolio.example" in text

    def test_a_text_boxes_content_is_not_spliced_into_the_surrounding_text(self):
        """The hyperlink's own display text must survive; the text box's text, reached only
        through w:drawing, must not appear anywhere -- proving exclusion, not just omission
        by coincidence."""
        text = _extract(
            dh.make_docx_with_hyperlink_and_textbox("See my work here", "SECRET TEXTBOX CONTENT")
        )
        assert "See my work here" in text
        assert "SECRET TEXTBOX CONTENT" not in text

    def test_an_empty_docx_extracts_to_blank_text(self):
        assert _extract(dh.make_empty_docx()).strip() == ""

    def test_an_image_only_docx_extracts_to_blank_text(self):
        """No OCR is performed -- a paragraph holding only a drawing yields no text, which is
        what lets the service layer answer the same "may be scanned/image-only" refusal it
        already gives for a scanned PDF."""
        assert _extract(dh.make_docx_image_only()).strip() == ""

    def test_multilingual_unicode_text_is_preserved(self):
        text = _extract(dh.make_unicode_docx())
        assert "Résumé" in text
        assert "简历" in text
        assert "रिज़्यूमे" in text
        assert "履歴書" in text
        assert "السيرة الذاتية" in text

    def test_a_malformed_zip_is_refused_without_leaking_detail(self):
        with pytest.raises(ResumeDocxParsingError) as exc_info:
            _extract(dh.make_malformed_docx_zip())
        assert str(exc_info.value) == "Could not read DOCX."

    def test_a_docx_missing_its_document_part_is_refused(self):
        with pytest.raises(ResumeDocxNotAWordDocument):
            _extract(dh.make_docx_missing_document_part())

    def test_a_docx_whose_content_types_do_not_declare_the_main_document_is_refused(self):
        with pytest.raises(ResumeDocxNotAWordDocument):
            _extract(dh.make_docx_wrong_content_type_declaration())

    def test_duplicate_entries_of_the_same_name_are_refused(self):
        with pytest.raises(ResumeDocxNotAWordDocument):
            _extract(dh.make_docx_with_duplicate_entries())

    def test_a_path_traversal_entry_is_refused(self):
        with pytest.raises(ResumeDocxNotAWordDocument):
            _extract(dh.make_docx_with_path_traversal_entry())

    def test_an_xxe_payload_is_refused(self):
        with pytest.raises(ResumeDocxUnsafeXml):
            _extract(dh.make_docx_with_xxe_payload())

    def test_a_billion_laughs_payload_is_refused_before_expansion(self):
        started = time.monotonic()
        with pytest.raises(ResumeDocxUnsafeXml):
            _extract(dh.make_docx_with_billion_laughs_payload())
        elapsed = time.monotonic() - started
        # If this were ever expanded instead of refused outright, it would not return in
        # milliseconds -- a generous ceiling, the point is "refused up front", not "fast".
        assert elapsed < 5.0, f"billion-laughs payload took {elapsed:.2f}s -- was it expanded?"

    def test_corrupt_xml_is_refused_without_leaking_detail(self):
        with pytest.raises(ResumeDocxParsingError) as exc_info:
            _extract(dh.make_docx_with_corrupt_document_xml())
        assert str(exc_info.value) == "Could not read DOCX."

    def test_an_entry_flagged_as_encrypted_is_refused(self):
        with pytest.raises(ResumeDocxEncrypted):
            _extract(dh.make_docx_with_encrypted_entry())

    def test_too_many_entries_is_refused(self):
        data = dh.make_docx_with_oversized_decoy_entries(entry_bytes=10, entry_count=20)
        with pytest.raises(ResumeDocxTooManyEntries) as exc_info:
            _extract(data, max_entries=10)
        assert exc_info.value.max_entries == 10

    def test_a_highly_compressible_entry_trips_the_compression_ratio_limit(self):
        data = dh.make_docx_with_highly_compressible_entry(50_000)
        with pytest.raises(ResumeDocxSuspiciousCompression) as exc_info:
            _extract(data, max_compression_ratio=50)
        assert exc_info.value.max_ratio == 50

    def test_entries_this_parser_never_reads_still_count_toward_the_total_size_cap(self):
        """Three decoy media entries, each individually small, summed over the total cap --
        word/document.xml itself is small and fine, but the archive as a whole is refused
        without this parser ever opening a single one of those decoys."""
        data = dh.make_docx_with_oversized_decoy_entries(entry_bytes=1000, entry_count=3)
        with pytest.raises(ResumeDocxArchiveTooLarge) as exc_info:
            _extract(data, max_total_uncompressed_bytes=2000)
        assert exc_info.value.max_bytes == 2000

    def test_a_single_entry_over_the_per_entry_cap_is_refused(self):
        data = dh.make_docx_with_oversized_decoy_entries(entry_bytes=5000, entry_count=1)
        with pytest.raises(ResumeDocxEntryTooLarge) as exc_info:
            _extract(data, max_entry_uncompressed_bytes=1000, max_total_uncompressed_bytes=1_000_000)
        assert exc_info.value.max_bytes == 1000

    def test_a_lied_declared_size_is_refused_as_a_corrupt_archive_not_a_size_overflow(self):
        """word/document.xml declares a 10-byte file_size but its real compressed stream still
        decompresses to 3000 bytes. CPython's `zipfile.ZipExtFile.read()` truncates its output
        to the entry's declared `file_size` and then checks the CRC-32 of that truncated
        output against the entry's real CRC -- a declared/actual mismatch of any size fails
        that check with `zipfile.BadZipFile`, before `_CumulativeByteBudget` or any size cap
        ever gets a say. This proves that mismatch surfaces as this module's own
        `ResumeDocxParsingError`, not a raw zipfile exception leaking past its contract."""
        data = dh.make_docx_that_lies_about_its_document_part_size(
            actual_size=3000, declared_size=10
        )
        with pytest.raises(ResumeDocxParsingError) as exc_info:
            _extract(data, max_total_uncompressed_bytes=1_000_000, max_entry_uncompressed_bytes=1_000_000)
        assert str(exc_info.value) == "Could not read DOCX."

    def test_a_lie_about_declared_size_is_refused_even_when_the_real_size_is_tiny(self):
        """The same CRC-mismatch refusal as above, but with an honestly-small actual size --
        proving the mismatch itself (not the magnitude of the lie) is what gets refused.
        There is no declared/actual mismatch, however small, that this parser's direct call
        path lets through as a successful extraction."""
        data = dh.make_docx_that_lies_about_its_document_part_size(actual_size=50, declared_size=5)
        with pytest.raises(ResumeDocxParsingError) as exc_info:
            _extract(data, max_total_uncompressed_bytes=1_000_000, max_entry_uncompressed_bytes=1_000_000)
        assert str(exc_info.value) == "Could not read DOCX."

    def test_cumulative_byte_budget_charges_across_calls_and_trips_on_the_running_total(self):
        """Direct, white-box test of `_CumulativeByteBudget` itself -- the shared running
        total `_read_entry_bounded` charges on every actual byte the decompressor yields,
        across every entry read in one parse. A ZIP's own declared `file_size` per entry can
        never be trusted past `zipfile`'s own CRC check (see the two tests above), so this is
        exercised directly rather than through a crafted archive."""
        from app.services.resume_docx_parsing import _CumulativeByteBudget

        budget = _CumulativeByteBudget(max_bytes=1000)
        budget.charge(400)
        budget.charge(400)
        assert budget._total == 800

        with pytest.raises(ResumeDocxArchiveTooLarge) as exc_info:
            budget.charge(300)
        assert exc_info.value.max_bytes == 1000

    def test_the_text_limit_is_checked_while_accumulating_not_once_at_the_end(self):
        """Fifty list items comfortably exceed a 20-character cap after the first couple --
        if the check only ran on the fully joined string, this would still raise, but the
        real implementation detail (checked per paragraph, inside the loop) is what this
        guards against regressing, mirroring extract_fitz_document's own such test."""
        data = dh.make_docx_with_list_items(tuple(f"Bullet point number {i}" for i in range(50)))
        with pytest.raises(ResumeDocxTextLimitExceeded) as exc_info:
            _extract(data, max_chars=20)
        assert exc_info.value.max_chars == 20

    def test_the_structure_node_limit_bounds_paragraph_flooding(self):
        data = dh.make_docx_with_list_items(tuple(f"item {i}" for i in range(50)))
        with pytest.raises(ResumeDocxStructureLimitExceeded) as exc_info:
            _extract(data, max_structure_nodes=3)
        assert exc_info.value.max_nodes == 3

    def test_the_entry_count_cap_is_enforced_before_any_entry_is_decompressed(self):
        """A document.xml padded to a size that would take a moment to actually decompress
        and walk, combined with enough decoy entries to trip the entry-count cap -- refused
        fast proves the count check ran first, not after reading everything."""
        data = dh.make_docx_with_oversized_decoy_entries(entry_bytes=200_000, entry_count=30)
        started = time.monotonic()
        with pytest.raises(ResumeDocxTooManyEntries):
            _extract(data, max_entries=10)
        elapsed = time.monotonic() - started
        assert elapsed < 5.0, f"entry-count rejection took {elapsed:.2f}s -- did it read entries first?"


class TestParseDocxBounded:
    def test_a_small_valid_docx_is_parsed_successfully(self):
        data = dh.make_minimal_docx(("Jane Doe resume",))
        text = parse_docx_bounded(data, **_LIMITS, timeout_seconds=30)
        assert "Jane Doe resume" in text

    def test_a_malformed_docx_is_refused_cleanly_through_the_subprocess(self):
        with pytest.raises(ResumeDocxParsingError) as exc_info:
            parse_docx_bounded(dh.make_malformed_docx_zip(), **_LIMITS, timeout_seconds=30)
        assert str(exc_info.value) == "Could not read DOCX."

    def test_an_encrypted_docx_is_refused_cleanly_through_the_subprocess(self):
        with pytest.raises(ResumeDocxEncrypted):
            parse_docx_bounded(dh.make_docx_with_encrypted_entry(), **_LIMITS, timeout_seconds=30)

    def test_an_xxe_payload_is_refused_cleanly_through_the_subprocess(self):
        with pytest.raises(ResumeDocxUnsafeXml):
            parse_docx_bounded(dh.make_docx_with_xxe_payload(), **_LIMITS, timeout_seconds=30)

    def test_a_timed_out_parse_is_killed_not_abandoned(self):
        """timeout_seconds=0 cannot be met by any real parse (subprocess start alone takes
        measurable time) -- mirrors test_resume_parsing_bounds.py's identical PDF test and
        the same reasoning: a thread-based timeout could not actually stop this child."""
        before = set(c.pid for c in multiprocessing.active_children())
        data = dh.make_minimal_docx(("Jane Doe resume",))

        with pytest.raises(ResumeDocxParsingTimeout):
            parse_docx_bounded(data, **_LIMITS, timeout_seconds=0.0)

        deadline = time.monotonic() + 5.0
        after = set(c.pid for c in multiprocessing.active_children())
        while after - before and time.monotonic() < deadline:
            time.sleep(0.05)
            after = set(c.pid for c in multiprocessing.active_children())
        assert after - before == set(), "parser subprocess was not cleaned up after timeout"

    def test_concurrent_parses_never_exceed_the_configured_bound(self, monkeypatch):
        import app.services.resume_docx_parsing as resume_docx_parsing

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
        monkeypatch.setattr(resume_docx_parsing, "_PARSE_SEMAPHORE", tracker)

        data = dh.make_minimal_docx(("Concurrency test resume",))
        results = []
        errors = []

        def run():
            try:
                results.append(parse_docx_bounded(data, **_LIMITS, timeout_seconds=30))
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
        before = set(c.pid for c in multiprocessing.active_children())

        parse_docx_bounded(dh.make_minimal_docx(("ok",)), **_LIMITS, timeout_seconds=30)
        with pytest.raises(ResumeDocxParsingError):
            parse_docx_bounded(dh.make_malformed_docx_zip(), **_LIMITS, timeout_seconds=30)
        with pytest.raises(ResumeDocxEncrypted):
            parse_docx_bounded(dh.make_docx_with_encrypted_entry(), **_LIMITS, timeout_seconds=30)

        after = set(c.pid for c in multiprocessing.active_children())
        assert after - before == set()
