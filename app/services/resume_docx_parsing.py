"""Bounded, isolated DOCX text extraction for untrusted student uploads.

A DOCX is a ZIP package of XML parts. Two independent kinds of threat follow from that, and
this module closes each with its own mechanism:

* **The archive itself can be a bomb.** A ZIP's central directory can declare thousands of
  entries, or an entry whose declared size is a lie, and `zipfile` will happily hand back
  whatever the compressed stream actually decompresses to -- which is why every size check
  below is enforced against bytes *actually read*, streamed in fixed chunks, never against
  the archive's own declared `file_size`/`compress_size` metadata (those are checked too, as
  a cheap pre-flight, but are not trusted on their own).
* **The XML inside it can be a bomb of a different kind.** `word/document.xml` is parsed with
  `defusedxml`, which refuses a DOCTYPE, an entity declaration, or an external reference
  before any expansion happens -- the stdlib `xml.etree.ElementTree` has no such refusal built
  in, so parsing an uploaded DOCX's XML with it directly would be exactly the XXE/billion-laughs
  surface this module exists to close.

Both checks, and the actual text walk below them, run inside a killable subprocess -- the same
mechanism `app/services/resume_parsing.py` uses for PDFs, and for the identical reason: a
pathological archive or a deeply nested tree is synchronous CPU work with no cooperative
cancellation point, so only a subprocess can be unconditionally stopped if it runs long. See
that module's docstring for the fuller argument; it is not repeated here.

**What this does NOT extract**, by deliberate design rather than oversight: headers, footers,
footnotes/endnotes, text boxes, embedded objects, and field codes (e.g. a PAGE field). The walk
below only descends into `w:p` -> `w:hyperlink`/`w:r` -> `w:t`/`w:tab`/`w:br`/`w:cr` -- it never
recurses into `w:drawing` (where images and text boxes live), so a text box's content cannot be
silently spliced into the middle of an unrelated paragraph's reading order. A hyperlink's
display text IS extracted (it is reached through `w:hyperlink`); its target URL is not. Macros
and embedded objects are never executed or read -- the walk only ever reads text nodes out of
one already-parsed XML tree.

`word/document.xml`'s body is walked exactly once, branching on each top-level child's tag
(`w:p` vs `w:tbl`), which is what keeps a table's own paragraphs from being counted twice -- the
duplication risk a document-wide "all paragraphs" pass plus a separate "all tables" pass would
have.
"""

import io
import logging
import multiprocessing as mp
import re
import threading
import xml.etree.ElementTree as ET
import zipfile
from multiprocessing.connection import Connection
from typing import Optional

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import ParseError as _SafeParseError
from defusedxml.ElementTree import fromstring as _safe_fromstring

from app.core.config import settings

logger = logging.getLogger(__name__)

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
_MAIN_DOCUMENT_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
)
_DOCUMENT_PART = "word/document.xml"
_CONTENT_TYPES_PART = "[Content_Types].xml"

_READ_CHUNK_BYTES = 65536

# DOCX/ZIP entry names are always forward-slash-separated regardless of the host OS that wrote
# them. Anything outside this set is refused outright -- not because it would ever be written
# to disk (it is not: every entry is read into memory via `zf.open`, never extracted), but
# because a name that does not look like a legitimate package part is itself a sign this is not
# an honestly-built DOCX, and refusing early is cheaper and clearer than trusting it further in.
_SAFE_ENTRY_NAME_RE = re.compile(r"^[A-Za-z0-9_.\[\]/ -]+$")


def _w(tag: str) -> str:
    return f"{{{_W_NS}}}{tag}"


def _ct(tag: str) -> str:
    return f"{{{_CT_NS}}}{tag}"


class ResumeDocxParsingError(Exception):
    """Base class for every way the bounded DOCX parser refuses or fails to produce text.

    Every message here is written to be API-response-safe on its own: no path, no XML
    fragment, no extracted resume text. Mirrors resume_parsing.ResumeParsingError's contract.
    """


class ResumeDocxTooManyEntries(ResumeDocxParsingError):
    def __init__(self, entry_count: int, max_entries: int) -> None:
        super().__init__(
            f"This DOCX file has {entry_count} internal parts, more than the "
            f"{max_entries}-part limit."
        )
        self.entry_count = entry_count
        self.max_entries = max_entries


class ResumeDocxArchiveTooLarge(ResumeDocxParsingError):
    def __init__(self, max_bytes: int) -> None:
        super().__init__(
            f"This DOCX file expands to more than the {max_bytes // 1_000_000}MB limit "
            "once decompressed."
        )
        self.max_bytes = max_bytes


class ResumeDocxEntryTooLarge(ResumeDocxParsingError):
    def __init__(self, max_bytes: int) -> None:
        super().__init__(
            f"This DOCX file contains a part larger than the {max_bytes // 1_000_000}MB "
            "per-part limit."
        )
        self.max_bytes = max_bytes


class ResumeDocxSuspiciousCompression(ResumeDocxParsingError):
    def __init__(self, max_ratio: int) -> None:
        super().__init__(f"This DOCX file's compression ratio exceeds the {max_ratio}x limit.")
        self.max_ratio = max_ratio


class ResumeDocxEncrypted(ResumeDocxParsingError):
    def __init__(self) -> None:
        super().__init__("This DOCX file is password-protected and cannot be analysed.")


class ResumeDocxNotAWordDocument(ResumeDocxParsingError):
    def __init__(self) -> None:
        super().__init__("This file is not a valid Word (.docx) document.")


class ResumeDocxUnsafeXml(ResumeDocxParsingError):
    def __init__(self) -> None:
        super().__init__("This DOCX file contains unsafe XML constructs and was refused.")


class ResumeDocxTextLimitExceeded(ResumeDocxParsingError):
    def __init__(self, max_chars: int) -> None:
        super().__init__(f"This DOCX's extracted text exceeds the {max_chars}-character limit.")
        self.max_chars = max_chars


class ResumeDocxStructureLimitExceeded(ResumeDocxParsingError):
    def __init__(self, max_nodes: int) -> None:
        super().__init__(
            f"This DOCX file's internal structure exceeds the {max_nodes}-node limit that "
            "can be safely parsed."
        )
        self.max_nodes = max_nodes


class ResumeDocxParsingTimeout(ResumeDocxParsingError):
    def __init__(self, timeout_seconds: float) -> None:
        super().__init__(f"DOCX parsing exceeded the {timeout_seconds:.0f}s budget.")
        self.timeout_seconds = timeout_seconds


def _validate_entry_name(name: str) -> bool:
    if not name or not _SAFE_ENTRY_NAME_RE.match(name):
        return False
    return ".." not in name.split("/")


class _CumulativeByteBudget:
    """Tracks actual decompressed bytes read across *every* entry actually read during one
    parse -- the real-bytes counterpart to `declared_total` in `_inspect_and_read_document_xml`
    below, which only ever sums the ZIP's own declared `file_size` field as a cheap pre-flight.
    CPython's `zipfile.ZipExtFile.read()` already refuses to deliver more bytes than an entry's
    declared `file_size` (it truncates its output and fails the truncated output's CRC-32
    check), so a lied-small `file_size` cannot itself smuggle extra bytes past `declared_total`
    today. This class is defense-in-depth that makes this module's own documented guarantee --
    "never trusted from the ZIP's own declared file_size" -- true by this module's own
    accounting rather than true only incidentally via an undocumented zipfile implementation
    detail: it charges what the decompressor actually yields, one shared running total across
    every `_read_entry_bounded` call in a single parse, never reset between entries and never
    double-counting a byte, so it stays correct even if a future change reads additional
    entries or the pre-flight loop itself is ever altered."""

    def __init__(self, max_bytes: int) -> None:
        self._max_bytes = max_bytes
        self._total = 0

    def charge(self, n: int) -> None:
        self._total += n
        if self._total > self._max_bytes:
            raise ResumeDocxArchiveTooLarge(self._max_bytes)


def _read_entry_bounded(
    zf: "zipfile.ZipFile",
    name: str,
    *,
    max_bytes: int,
    cumulative: "_CumulativeByteBudget",
) -> bytes:
    """Read one entry's decompressed bytes, aborting the moment the running total -- counted
    from what the decompressor actually yields, never from the entry's declared size -- would
    exceed `max_bytes` for this entry, or [cumulative] would exceed the archive-wide budget
    across every entry read so far in this parse."""
    chunks: list[bytes] = []
    total = 0
    try:
        with zf.open(name) as fh:
            while True:
                chunk = fh.read(_READ_CHUNK_BYTES)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise ResumeDocxEntryTooLarge(max_bytes)
                cumulative.charge(len(chunk))
                chunks.append(chunk)
    except RuntimeError as exc:
        # zipfile raises plain RuntimeError for an entry that turns out to need a password --
        # unreachable in normal operation since the flag_bits check below runs first for every
        # entry, kept as defense in depth rather than letting it surface as an unhandled error.
        raise ResumeDocxEncrypted() from exc
    except zipfile.BadZipFile as exc:
        # zipfile's own ZipExtFile truncates what .read() can ever return to the entry's
        # declared file_size (it tracks remaining output against that field directly, not
        # against the compressed stream's real end), and raises this -- not ResumeDocxEntryTooLarge
        # or anything of ours -- the moment the CRC computed over what it actually decompressed
        # disagrees with the central directory's recorded CRC, which is exactly what happens for
        # a tampered or truncated entry. Without this, that raw zipfile type would escape every
        # caller that catches ResumeDocxParsingError, on the direct (non-subprocess) call path.
        raise ResumeDocxParsingError("Could not read DOCX.") from exc
    return b"".join(chunks)


def _inspect_and_read_document_xml(
    file_bytes: bytes,
    *,
    max_entries: int,
    max_total_uncompressed_bytes: int,
    max_entry_uncompressed_bytes: int,
    max_compression_ratio: int,
) -> bytes:
    """Validate the ZIP package is safe to read further, then return `word/document.xml`'s
    raw bytes -- the one part the text walk below actually needs. No other entry's content is
    ever read; entries other than the two named here only ever have their central-directory
    metadata inspected, never their bytes decompressed."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(file_bytes))
    except zipfile.BadZipFile as exc:
        raise ResumeDocxParsingError("Could not read DOCX.") from exc

    try:
        infos = zf.infolist()
    except Exception as exc:  # noqa: BLE001 -- a crafted central directory can raise oddly
        raise ResumeDocxParsingError("Could not read DOCX.") from exc

    if len(infos) > max_entries:
        raise ResumeDocxTooManyEntries(len(infos), max_entries)

    seen_names: set[str] = set()
    declared_total = 0
    for info in infos:
        name = info.filename
        if not _validate_entry_name(name) or name in seen_names:
            raise ResumeDocxNotAWordDocument()
        seen_names.add(name)
        if info.flag_bits & 0x1:
            raise ResumeDocxEncrypted()
        if info.file_size > max_entry_uncompressed_bytes:
            raise ResumeDocxEntryTooLarge(max_entry_uncompressed_bytes)
        declared_total += info.file_size
        if declared_total > max_total_uncompressed_bytes:
            raise ResumeDocxArchiveTooLarge(max_total_uncompressed_bytes)
        if info.compress_size > 0 and info.file_size / info.compress_size > max_compression_ratio:
            raise ResumeDocxSuspiciousCompression(max_compression_ratio)

    if _CONTENT_TYPES_PART not in seen_names or _DOCUMENT_PART not in seen_names:
        raise ResumeDocxNotAWordDocument()

    # One budget, shared across both reads below, charged with actual decompressed bytes --
    # not the `declared_total` above, which only ever sums the untrusted `file_size` field.
    cumulative = _CumulativeByteBudget(max_total_uncompressed_bytes)

    content_types_bytes = _read_entry_bounded(
        zf, _CONTENT_TYPES_PART, max_bytes=max_entry_uncompressed_bytes, cumulative=cumulative
    )
    if not _declares_main_document(content_types_bytes):
        raise ResumeDocxNotAWordDocument()

    return _read_entry_bounded(
        zf, _DOCUMENT_PART, max_bytes=max_entry_uncompressed_bytes, cumulative=cumulative
    )


def _safe_xml_fromstring(data: bytes) -> ET.Element:
    try:
        return _safe_fromstring(data, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except DefusedXmlException as exc:
        raise ResumeDocxUnsafeXml() from exc
    except _SafeParseError as exc:
        raise ResumeDocxParsingError("Could not read DOCX.") from exc


def _declares_main_document(content_types_bytes: bytes) -> bool:
    """[Content_Types].xml must itself declare word/document.xml as the WordprocessingML main
    document part -- the structural check behind "validate the actual content, not just the
    extension" for the package as a whole, on top of the HTTP Content-Type / magic-byte checks
    the API layer already does on the outer file."""
    try:
        root = _safe_xml_fromstring(content_types_bytes)
    except ResumeDocxParsingError:
        return False
    if root.tag != _ct("Types"):
        return False
    for override in root.findall(_ct("Override")):
        if (
            override.get("PartName") == f"/{_DOCUMENT_PART}"
            and override.get("ContentType") == _MAIN_DOCUMENT_CONTENT_TYPE
        ):
            return True
    return False


def _collect_run_text(node: ET.Element, bits: list[str]) -> None:
    """Depth-first text collection, but only through the containers that are genuinely part of
    a paragraph's reading order: the paragraph itself, hyperlinks (for their display text), and
    runs. Everything else -- `w:rPr`/`w:pPr` (formatting), `w:drawing` (images, text boxes),
    `w:fldSimple`/`w:fldChar` (field codes) -- is a dead end here on purpose; see the module
    docstring's "What this does NOT extract"."""
    for child in node:
        tag = child.tag
        if tag == _w("t"):
            bits.append(child.text or "")
        elif tag == _w("tab"):
            bits.append("\t")
        elif tag in (_w("br"), _w("cr")):
            bits.append("\n")
        elif tag in (_w("hyperlink"), _w("r")):
            _collect_run_text(child, bits)


def _paragraph_text(p: ET.Element) -> str:
    bits: list[str] = []
    _collect_run_text(p, bits)
    return "".join(bits)


def _is_list_paragraph(p: ET.Element) -> bool:
    ppr = p.find(_w("pPr"))
    if ppr is None:
        return False
    return ppr.find(_w("numPr")) is not None


def _walk_body(body: ET.Element, *, max_chars: int, max_nodes: int) -> str:
    """Walk `w:body`'s direct children exactly once, branching on tag -- the one-pass design
    that keeps a table's cells from also being counted by a separate "every paragraph in the
    document" pass. Both the character total and the node count are checked while
    accumulating, never after the fact, mirroring extract_fitz_document's own discipline."""
    parts: list[str] = []
    total_chars = 0
    node_count = 0

    def emit(text: str) -> None:
        nonlocal total_chars
        total_chars += len(text)
        if total_chars > max_chars:
            raise ResumeDocxTextLimitExceeded(max_chars)
        parts.append(text)

    def count_node() -> None:
        nonlocal node_count
        node_count += 1
        if node_count > max_nodes:
            raise ResumeDocxStructureLimitExceeded(max_nodes)

    for child in body:
        tag = child.tag
        if tag == _w("p"):
            count_node()
            prefix = "- " if _is_list_paragraph(child) else ""
            emit(prefix + _paragraph_text(child) + "\n")
        elif tag == _w("tbl"):
            for row in child.findall(_w("tr")):
                count_node()
                cells = [
                    _paragraph_text_joined(cell.findall(_w("p"))) for cell in row.findall(_w("tc"))
                ]
                emit(" | ".join(cells) + "\n")
        # Anything else at body level (w:sectPr and the like) is document-wide formatting
        # metadata, not content, and is silently skipped.

    return "".join(parts)


def _paragraph_text_joined(paragraphs: list[ET.Element]) -> str:
    return " ".join(_paragraph_text(p) for p in paragraphs).strip()


def extract_docx_document(
    file_bytes: bytes,
    *,
    max_entries: int,
    max_total_uncompressed_bytes: int,
    max_entry_uncompressed_bytes: int,
    max_compression_ratio: int,
    max_chars: int,
    max_structure_nodes: int,
) -> str:
    """The actual bound-enforcing extraction, given raw DOCX bytes. Directly callable (and
    directly unit-testable) without a subprocess -- the subprocess wrapper below exists only to
    bound wall-clock time and make an overrunning parse killable, not to change what counts as
    safe. Mirrors resume_parsing.extract_fitz_document's role."""
    document_bytes = _inspect_and_read_document_xml(
        file_bytes,
        max_entries=max_entries,
        max_total_uncompressed_bytes=max_total_uncompressed_bytes,
        max_entry_uncompressed_bytes=max_entry_uncompressed_bytes,
        max_compression_ratio=max_compression_ratio,
    )
    root = _safe_xml_fromstring(document_bytes)
    if root.tag != _w("document"):
        raise ResumeDocxNotAWordDocument()
    body = root.find(_w("body"))
    if body is None:
        raise ResumeDocxNotAWordDocument()
    return _walk_body(body, max_chars=max_chars, max_nodes=max_structure_nodes)


def _worker(
    file_bytes: bytes,
    max_entries: int,
    max_total_uncompressed_bytes: int,
    max_entry_uncompressed_bytes: int,
    max_compression_ratio: int,
    max_chars: int,
    max_structure_nodes: int,
    conn: Connection,
) -> None:
    """Runs in the child process. Sends exactly one `(kind, payload)` tuple, then exits -- same
    contract as resume_parsing._worker, for the same reason (no exception object, no traceback,
    ever crosses the pipe)."""
    try:
        text = extract_docx_document(
            file_bytes,
            max_entries=max_entries,
            max_total_uncompressed_bytes=max_total_uncompressed_bytes,
            max_entry_uncompressed_bytes=max_entry_uncompressed_bytes,
            max_compression_ratio=max_compression_ratio,
            max_chars=max_chars,
            max_structure_nodes=max_structure_nodes,
        )
        conn.send(("ok", text))
    except ResumeDocxTooManyEntries as exc:
        conn.send(("too_many_entries", (exc.entry_count, exc.max_entries)))
    except ResumeDocxArchiveTooLarge as exc:
        conn.send(("archive_too_large", exc.max_bytes))
    except ResumeDocxEntryTooLarge as exc:
        conn.send(("entry_too_large", exc.max_bytes))
    except ResumeDocxSuspiciousCompression as exc:
        conn.send(("suspicious_compression", exc.max_ratio))
    except ResumeDocxEncrypted:
        conn.send(("encrypted", None))
    except ResumeDocxNotAWordDocument:
        conn.send(("not_a_word_document", None))
    except ResumeDocxUnsafeXml:
        conn.send(("unsafe_xml", None))
    except ResumeDocxTextLimitExceeded as exc:
        conn.send(("text_limit", exc.max_chars))
    except ResumeDocxStructureLimitExceeded as exc:
        conn.send(("structure_limit", exc.max_nodes))
    except Exception as exc:  # noqa: BLE001 -- must never propagate unhandled, see above
        logger.warning("resume DOCX parse failed in subprocess: %s", type(exc).__name__)
        conn.send(("error", None))
    finally:
        conn.close()


# Independently tunable from the PDF parser's own bound -- see
# app.core.config.Settings.resume_docx_parse_max_concurrency.
_PARSE_SEMAPHORE = threading.BoundedSemaphore(settings.resume_docx_parse_max_concurrency)


def _terminate(process: "mp.process.BaseProcess") -> None:
    if not process.is_alive():
        process.join(timeout=5)
        return
    process.terminate()
    process.join(timeout=5)
    if process.is_alive():
        logger.warning("resume DOCX parser subprocess ignored terminate(); killing it")
        process.kill()
        process.join(timeout=5)


def parse_docx_bounded(
    file_bytes: bytes,
    *,
    max_entries: Optional[int] = None,
    max_total_uncompressed_bytes: Optional[int] = None,
    max_entry_uncompressed_bytes: Optional[int] = None,
    max_compression_ratio: Optional[int] = None,
    max_chars: Optional[int] = None,
    max_structure_nodes: Optional[int] = None,
    timeout_seconds: Optional[float] = None,
) -> str:
    """Extract a DOCX's text, bounded by entry count, decompressed size (total and per-entry),
    compression ratio, extracted-text size, structural node count, and wall clock. Runs the
    real parse in an isolated subprocess and blocks the calling thread until it finishes, fails,
    or is killed for overrunning its budget -- safe to call from a threadpool worker."""
    max_entries = settings.resume_max_docx_entries if max_entries is None else max_entries
    max_total_uncompressed_bytes = (
        settings.resume_max_docx_total_uncompressed_bytes
        if max_total_uncompressed_bytes is None
        else max_total_uncompressed_bytes
    )
    max_entry_uncompressed_bytes = (
        settings.resume_max_docx_entry_uncompressed_bytes
        if max_entry_uncompressed_bytes is None
        else max_entry_uncompressed_bytes
    )
    max_compression_ratio = (
        settings.resume_max_docx_compression_ratio
        if max_compression_ratio is None
        else max_compression_ratio
    )
    max_chars = settings.resume_max_extracted_text_chars if max_chars is None else max_chars
    max_structure_nodes = (
        settings.resume_max_docx_structure_nodes if max_structure_nodes is None else max_structure_nodes
    )
    timeout_seconds = (
        settings.resume_parse_timeout_seconds if timeout_seconds is None else timeout_seconds
    )

    with _PARSE_SEMAPHORE:
        ctx = mp.get_context("spawn")
        parent_conn, child_conn = ctx.Pipe(duplex=False)
        process = ctx.Process(
            target=_worker,
            args=(
                file_bytes,
                max_entries,
                max_total_uncompressed_bytes,
                max_entry_uncompressed_bytes,
                max_compression_ratio,
                max_chars,
                max_structure_nodes,
                child_conn,
            ),
            daemon=True,
        )
        process.start()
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
    if kind == "too_many_entries":
        entry_count, max_entries_sent = payload
        raise ResumeDocxTooManyEntries(entry_count, max_entries_sent)
    if kind == "archive_too_large":
        raise ResumeDocxArchiveTooLarge(payload)
    if kind == "entry_too_large":
        raise ResumeDocxEntryTooLarge(payload)
    if kind == "suspicious_compression":
        raise ResumeDocxSuspiciousCompression(payload)
    if kind == "encrypted":
        raise ResumeDocxEncrypted()
    if kind == "not_a_word_document":
        raise ResumeDocxNotAWordDocument()
    if kind == "unsafe_xml":
        raise ResumeDocxUnsafeXml()
    if kind == "text_limit":
        raise ResumeDocxTextLimitExceeded(payload)
    if kind == "structure_limit":
        raise ResumeDocxStructureLimitExceeded(payload)
    if kind == "timeout":
        logger.warning(
            "resume DOCX parse exceeded its %.0fs budget; subprocess terminated", timeout_seconds
        )
        raise ResumeDocxParsingTimeout(timeout_seconds)
    raise ResumeDocxParsingError("Could not read DOCX.")
