import io

import fitz


def make_pdf_with_text(text: str) -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), text)
    return doc.tobytes()


def make_empty_pdf() -> bytes:
    doc = fitz.open()
    doc.new_page()
    return doc.tobytes()


def make_pdf_with_pages(page_count: int, text: str = "Resume content") -> bytes:
    """A PDF with exactly `page_count` pages, each carrying a little real text -- for the
    Phase R1.1 page-count boundary tests, where the count must be exact and controllable."""
    doc = fitz.open()
    for i in range(page_count):
        page = doc.new_page()
        page.insert_text((72, 72), f"{text} - page {i + 1}")
    return doc.tobytes()


def make_malformed_pdf() -> bytes:
    """Starts with a real PDF magic number (so it clears the upload route's own byte-sniff
    check) but has no valid structure after it, so PyMuPDF's own open() fails."""
    return b"%PDF-1.4\n" + (b"this is not a real pdf object stream\n" * 20)


def make_encrypted_pdf(password: str = "s3cr3t") -> bytes:
    """A real, structurally valid PDF that requires a password to open."""
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Confidential resume content")
    buf = io.BytesIO()
    doc.save(buf, encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw=password, user_pw=password)
    return buf.getvalue()


def make_multi_column_pdf() -> bytes:
    """Two real, separately-positioned text blocks far enough apart on the x-axis to
    trigger the ats_scoring layout module's multi-column heuristic."""
    doc = fitz.open()
    page = doc.new_page()
    for i in range(4):
        page.insert_text((50, 100 + i * 20), f"Left column line {i}")
        page.insert_text((320, 100 + i * 20), f"Right column line {i}")
    return doc.tobytes()


def make_single_column_pdf_with_right_aligned_dates() -> bytes:
    """A single-column layout where several lines also carry a short right-aligned date
    fragment (a very common, legitimate resume pattern) -- must NOT be flagged as
    multi-column, since the right-hand content is nowhere near as substantial as a real
    second column."""
    doc = fitz.open()
    page = doc.new_page()
    for i in range(8):
        page.insert_text((50, 100 + i * 20), f"Experience bullet describing real work item {i}")
    for i in range(2):
        page.insert_text((450, 100 + i * 20), "2025")
    return doc.tobytes()
