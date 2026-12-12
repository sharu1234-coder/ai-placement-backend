"""Hand-built DOCX (OOXML WordprocessingML) fixtures for the Phase M2 parser tests.

Deliberately built with the stdlib `zipfile` module and plain string templates, not
`python-docx` -- the parser under test (`app.services.resume_docx_parsing`) is itself a
from-scratch, narrowly-scoped reader rather than a wrapper around that library (see that
module's docstring for why), so its fixtures are built the same way: by hand, at the ZIP/XML
level, so a malicious or malformed case can be constructed exactly as described rather than
however a well-behaved authoring library happens to produce it.
"""

import io
import struct
import warnings
import zipfile

_CONTENT_TYPES_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    "</Types>"
)

_PACKAGE_RELS_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" '
    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
    'Target="word/document.xml"/>'
    "</Relationships>"
)

_DOCUMENT_XML_TEMPLATE = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
    "<w:body>{body}<w:sectPr/></w:body>"
    "</w:document>"
)


def _build_docx(body_xml: str, *, content_types_xml: str = _CONTENT_TYPES_XML) -> bytes:
    """Assemble a complete, structurally valid DOCX package around a `<w:body>` inner XML
    fragment -- the one thing every fixture below actually varies."""
    document_xml = _DOCUMENT_XML_TEMPLATE.format(body=body_xml)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("_rels/.rels", _PACKAGE_RELS_XML)
        zf.writestr("word/document.xml", document_xml)
    return buf.getvalue()


def make_minimal_docx(paragraphs: tuple = ("Jane Doe — Software Engineer",)) -> bytes:
    body = "".join(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs)
    return _build_docx(body)


def make_docx_with_list_items(items: tuple) -> bytes:
    body = "".join(
        "<w:p><w:pPr><w:numPr><w:ilvl w:val=\"0\"/><w:numId w:val=\"1\"/></w:numPr></w:pPr>"
        f"<w:r><w:t>{item}</w:t></w:r></w:p>"
        for item in items
    )
    return _build_docx(body)


def make_docx_with_table(rows: tuple) -> bytes:
    """`rows` is a tuple of tuples of cell text, e.g. (("Skill", "Level"), ("Python", "5y"))."""
    tr_xml = []
    for row in rows:
        tc_xml = "".join(f"<w:tc><w:p><w:r><w:t>{cell}</w:t></w:r></w:p></w:tc>" for cell in row)
        tr_xml.append(f"<w:tr>{tc_xml}</w:tr>")
    body = f"<w:tbl>{''.join(tr_xml)}</w:tbl>"
    return _build_docx(body)


def make_docx_with_hyperlink(display_text: str = "Portfolio") -> bytes:
    body = f'<w:p><w:hyperlink r:id="rId2"><w:r><w:t>{display_text}</w:t></w:r></w:hyperlink></w:p>'
    return _build_docx(body)


def make_empty_docx() -> bytes:
    """A structurally valid DOCX with no paragraphs at all -- body holds only the
    document-wide `w:sectPr` the template always appends."""
    return _build_docx("")


def make_docx_image_only() -> bytes:
    """A paragraph containing a drawing (the real container for an embedded picture) and no
    `w:t` anywhere -- simulates a resume that is a pasted screenshot/scan with nothing for the
    parser to read, which is the case the "OCR is not supported" message exists for."""
    body = (
        "<w:p><w:r><w:drawing>"
        '<wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
        "<a:graphic xmlns:a=\"http://schemas.openxmlformats.org/drawingml/2006/main\"/>"
        "</wp:inline>"
        "</w:drawing></w:r></w:p>"
    )
    return _build_docx(body)


def make_docx_with_hyperlink_and_textbox(display_text: str, textbox_text: str) -> bytes:
    """A hyperlink's display text sits in the normal reading order; a text box's text sits
    inside `w:drawing` and must NOT appear in the extracted text at all -- this is what proves
    that, not just that the hyperlink case alone works."""
    body = (
        f'<w:p><w:hyperlink r:id="rId2"><w:r><w:t>{display_text}</w:t></w:r></w:hyperlink></w:p>'
        "<w:p><w:r><w:drawing>"
        '<wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
        '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        '<a:graphicData><wps:txbx xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">'
        f"<w:txbxContent><w:p><w:r><w:t>{textbox_text}</w:t></w:r></w:p></w:txbxContent>"
        "</wps:txbx></a:graphicData></a:graphic></wp:inline>"
        "</w:drawing></w:r></w:p>"
    )
    return _build_docx(body)


def make_unicode_docx() -> bytes:
    text = "Résumé — 简历 — रिज़्यूमे —履歴書 — السيرة الذاتية"
    return make_minimal_docx((text,))


def make_malformed_docx_zip() -> bytes:
    """Starts with a real ZIP local-file-header magic number (so it clears the upload route's
    byte-sniff check) but has no valid structure after it, so `zipfile.ZipFile()` itself fails
    to open it -- the DOCX analogue of pdf_helpers.make_malformed_pdf."""
    return b"PK\x03\x04" + (b"this is not a real zip central directory\n" * 20)


def make_docx_missing_document_part() -> bytes:
    """A valid ZIP, with a valid [Content_Types].xml, but no word/document.xml at all --
    e.g. an unrelated OOXML package (or a renamed .xlsx) wearing a .docx extension."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _CONTENT_TYPES_XML)
        zf.writestr("_rels/.rels", _PACKAGE_RELS_XML)
        zf.writestr("xl/workbook.xml", "<workbook/>")
    return buf.getvalue()


def make_docx_wrong_content_type_declaration() -> bytes:
    """word/document.xml exists and is well-formed, but [Content_Types].xml never declares it
    as the WordprocessingML main document -- the package-level analogue of a spoofed
    Content-Type header, caught by _declares_main_document rather than by the HTTP layer."""
    wrong_content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="xml" ContentType="application/xml"/>'
        "</Types>"
    )
    return _build_docx(
        "<w:p><w:r><w:t>Should never be reached</w:t></w:r></w:p>",
        content_types_xml=wrong_content_types,
    )


def make_docx_with_duplicate_entries() -> bytes:
    """Two entries named word/document.xml -- a legal ZIP construction (the format has no
    uniqueness rule) that some tools resolve to "whichever one a particular reader picks",
    which is exactly the ambiguity the duplicate-name refusal below exists to close."""
    buf = io.BytesIO()
    with warnings.catch_warnings():
        # zipfile warns on this and still writes it -- the fixture needs it to exist, not to
        # be silent about existing.
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", _CONTENT_TYPES_XML)
            zf.writestr("_rels/.rels", _PACKAGE_RELS_XML)
            zf.writestr("word/document.xml", _DOCUMENT_XML_TEMPLATE.format(body="<w:p/>"))
            zf.writestr("word/document.xml", _DOCUMENT_XML_TEMPLATE.format(body="<w:p/>"))
    return buf.getvalue()


def make_docx_with_path_traversal_entry() -> bytes:
    """An otherwise-valid package with one extra entry whose name climbs out of the package
    root -- never extracted to disk by this parser (every entry is read via `zf.open`, not
    `extractall`), but refused on sight regardless, per the brief's explicit requirement."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _CONTENT_TYPES_XML)
        zf.writestr("_rels/.rels", _PACKAGE_RELS_XML)
        zf.writestr("word/document.xml", _DOCUMENT_XML_TEMPLATE.format(body="<w:p/>"))
        zf.writestr("../../evil.txt", "pwned")
    return buf.getvalue()


def make_docx_with_xxe_payload() -> bytes:
    """word/document.xml carries a DOCTYPE with an external entity reference -- must be
    refused by the XML layer before any expansion/resolution is attempted, regardless of
    whether the referenced resource would even exist."""
    malicious_document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<!DOCTYPE w:document [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:p><w:r><w:t>&xxe;</w:t></w:r></w:p></w:body>"
        "</w:document>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _CONTENT_TYPES_XML)
        zf.writestr("_rels/.rels", _PACKAGE_RELS_XML)
        zf.writestr("word/document.xml", malicious_document_xml)
    return buf.getvalue()


def make_docx_with_billion_laughs_payload() -> bytes:
    """The classic internal-entity exponential-expansion DOCTYPE, in place of real body
    content -- must be refused before any entity is expanded, not merely bounded afterward."""
    malicious_document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        "<!DOCTYPE w:document ["
        '<!ENTITY lol0 "lol">'
        '<!ENTITY lol1 "&lol0;&lol0;&lol0;&lol0;&lol0;&lol0;&lol0;&lol0;&lol0;&lol0;">'
        '<!ENTITY lol2 "&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;">'
        "]>"
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:p><w:r><w:t>&lol2;</w:t></w:r></w:p></w:body>"
        "</w:document>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _CONTENT_TYPES_XML)
        zf.writestr("_rels/.rels", _PACKAGE_RELS_XML)
        zf.writestr("word/document.xml", malicious_document_xml)
    return buf.getvalue()


def make_docx_with_corrupt_document_xml() -> bytes:
    """A valid ZIP whose word/document.xml is not well-formed XML at all."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _CONTENT_TYPES_XML)
        zf.writestr("_rels/.rels", _PACKAGE_RELS_XML)
        zf.writestr("word/document.xml", "<w:document><w:body><w:p>unterminated")
    return buf.getvalue()


def make_docx_with_highly_compressible_entry(decompressed_size: int) -> bytes:
    """word/document.xml's content is real (truthfully compressed by zipfile, nothing forged)
    but is `decompressed_size` bytes of a single repeated character -- compresses to a tiny
    fraction of that, the same property every classic zip-bomb construction relies on."""
    payload = "A" * decompressed_size
    return _build_docx(f"<w:p><w:r><w:t>{payload}</w:t></w:r></w:p>")


def _patch_entry_flag_bits(zip_bytes: bytes, target_name: str, bit: int = 0x1) -> bytes:
    """Flip a general-purpose bit flag (default: bit 0, "this entry is encrypted") on exactly
    the named entry's local file header and central directory record, leaving every other byte
    -- including every other entry -- untouched. Used to produce a fixture whose declared
    encryption flag is set without needing to actually implement ZipCrypto, since the parser
    under test refuses on the flag alone and never attempts to read an encrypted entry's bytes."""
    raw = bytearray(zip_bytes)
    target = target_name.encode("utf-8")

    idx = 0
    while True:
        idx = raw.find(b"PK\x03\x04", idx)
        if idx == -1:
            break
        name_len = struct.unpack_from("<H", raw, idx + 26)[0]
        extra_len = struct.unpack_from("<H", raw, idx + 28)[0]
        name = bytes(raw[idx + 30 : idx + 30 + name_len])
        if name == target:
            flag_off = idx + 6
            flags = struct.unpack_from("<H", raw, flag_off)[0]
            struct.pack_into("<H", raw, flag_off, flags | bit)
        idx += 30 + name_len + extra_len

    idx = 0
    while True:
        idx = raw.find(b"PK\x01\x02", idx)
        if idx == -1:
            break
        name_len = struct.unpack_from("<H", raw, idx + 28)[0]
        extra_len = struct.unpack_from("<H", raw, idx + 30)[0]
        comment_len = struct.unpack_from("<H", raw, idx + 32)[0]
        name = bytes(raw[idx + 46 : idx + 46 + name_len])
        if name == target:
            flag_off = idx + 8
            flags = struct.unpack_from("<H", raw, flag_off)[0]
            struct.pack_into("<H", raw, flag_off, flags | bit)
        idx += 46 + name_len + extra_len + comment_len

    return bytes(raw)


def make_docx_with_encrypted_entry() -> bytes:
    """An otherwise entirely ordinary, valid DOCX whose word/document.xml carries a forced
    encryption flag -- see _patch_entry_flag_bits. The parser must refuse it on the flag alone,
    before ever calling `zf.open` on that entry."""
    docx_bytes = make_minimal_docx(("Confidential resume content",))
    return _patch_entry_flag_bits(docx_bytes, "word/document.xml")


def _patch_entry_uncompressed_size(zip_bytes: bytes, target_name: str, declared_size: int) -> bytes:
    """Overwrite the declared "uncompressed size" field on exactly the named entry's local
    file header and central directory record, leaving its compressed data stream (and CRC)
    untouched -- so the entry's real compressed bytes and CRC-32 still match its true, larger
    size, but its declared `file_size` metadata lies about that. CPython's own
    `zipfile.ZipExtFile.read()` truncates its output to the declared size and then checks the
    truncated output's CRC-32 against the entry's real one, so this lie is caught as a
    CRC-32 mismatch (`zipfile.BadZipFile`) rather than silently returned as extra bytes."""
    raw = bytearray(zip_bytes)
    target = target_name.encode("utf-8")

    idx = 0
    while True:
        idx = raw.find(b"PK\x03\x04", idx)
        if idx == -1:
            break
        name_len = struct.unpack_from("<H", raw, idx + 26)[0]
        extra_len = struct.unpack_from("<H", raw, idx + 28)[0]
        name = bytes(raw[idx + 30 : idx + 30 + name_len])
        if name == target:
            struct.pack_into("<I", raw, idx + 22, declared_size)
        idx += 30 + name_len + extra_len

    idx = 0
    while True:
        idx = raw.find(b"PK\x01\x02", idx)
        if idx == -1:
            break
        name_len = struct.unpack_from("<H", raw, idx + 28)[0]
        extra_len = struct.unpack_from("<H", raw, idx + 30)[0]
        comment_len = struct.unpack_from("<H", raw, idx + 32)[0]
        name = bytes(raw[idx + 46 : idx + 46 + name_len])
        if name == target:
            struct.pack_into("<I", raw, idx + 24, declared_size)
        idx += 46 + name_len + extra_len + comment_len

    return bytes(raw)


def make_docx_that_lies_about_its_document_part_size(
    *, actual_size: int, declared_size: int
) -> bytes:
    """word/document.xml's real compressed stream genuinely decompresses to `actual_size`
    bytes of real paragraph text -- but its declared `file_size`, patched in both the local
    header and the central directory, lies that it is only `declared_size` bytes.
    `declared_total`'s central-directory pre-flight sees only the lie and sails through, but
    `zipfile.ZipExtFile.read()` truncates its output to the declared size and then fails that
    truncated output's CRC-32 check against the entry's real CRC -- so any declared/actual
    mismatch here is refused as a corrupt archive, not silently read past its declared size."""
    payload = "A" * actual_size
    docx_bytes = _build_docx(f"<w:p><w:r><w:t>{payload}</w:t></w:r></w:p>")
    return _patch_entry_uncompressed_size(docx_bytes, "word/document.xml", declared_size)


def make_docx_with_oversized_decoy_entries(
    *, entry_bytes: int, entry_count: int
) -> bytes:
    """A valid, readable document.xml plus `entry_count` extra media-like entries of
    `entry_bytes` real (incompressible) bytes each -- entries this parser never opens or
    reads, so only the central-directory metadata pass (summed across every entry, read or
    not) can catch an archive-wide total this large."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _CONTENT_TYPES_XML)
        zf.writestr("_rels/.rels", _PACKAGE_RELS_XML)
        zf.writestr(
            "word/document.xml",
            _DOCUMENT_XML_TEMPLATE.format(body="<w:p><w:r><w:t>Resume text</w:t></w:r></w:p>"),
        )
        for i in range(entry_count):
            # os.urandom-equivalent incompressible filler, generated deterministically so the
            # fixture needs no extra import -- its only job is to resist compression, not to
            # be unpredictable.
            filler = bytes((i * 7 + j * 31) % 256 for j in range(entry_bytes))
            zf.writestr(f"word/media/image{i}.bin", filler)
    return buf.getvalue()
