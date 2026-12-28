from pathlib import Path
from typing import Optional

import pytest

from app.ai.provider import AIGenerationError, AIProvider, get_ai_provider
from app.ai.schemas.resume import ParsedResume, ResumeEducation, ResumeExperience
from app.core.config import settings
from app.main import app
from tests.fixtures.docx_helpers import (
    make_docx_image_only,
    make_docx_missing_document_part,
    make_docx_with_duplicate_entries,
    make_docx_with_encrypted_entry,
    make_docx_with_hyperlink,
    make_docx_with_list_items,
    make_docx_with_table,
    make_docx_wrong_content_type_declaration,
    make_malformed_docx_zip,
    make_minimal_docx,
)
from tests.fixtures.pdf_helpers import (
    make_empty_pdf,
    make_encrypted_pdf,
    make_malformed_pdf,
    make_pdf_with_pages,
    make_pdf_with_text,
)

_DOCX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

SAMPLE_PARSED_RESUME = ParsedResume(
    skills=["Python", "SQL"],
    education=[ResumeEducation(institution="IIT Bombay", degree="B.Tech")],
    experience=[ResumeExperience(company="Acme Corp", title="Intern")],
    projects=[],
    certifications=[],
    ats_score=72.0,
    weak_sections=["no quantified achievements"],
    extraction_confidence=0.85,
)


class FakeAIProvider(AIProvider):
    def __init__(self, parsed: Optional[ParsedResume] = None, should_fail: bool = False):
        self._parsed = parsed
        self._should_fail = should_fail

    def generate_structured(self, prompt, schema):
        if self._should_fail:
            raise AIGenerationError("fake failure")
        return self._parsed

    def generate_text(self, prompt):
        return "fake text"


@pytest.fixture()
def auth_headers(client):
    client.post("/auth/signup", json={"email": "resume@example.com", "password": "supersecret123"})
    token = client.post(
        "/auth/login", json={"email": "resume@example.com", "password": "supersecret123"}
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(autouse=True)
def isolated_upload_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))


@pytest.fixture()
def use_fake_ai():
    def _use(provider: AIProvider):
        app.dependency_overrides[get_ai_provider] = lambda: provider
        return provider

    yield _use
    app.dependency_overrides.pop(get_ai_provider, None)


def _parse_status(client, headers, resume_id):
    """What a real client does after a 202: read the deferred parse's outcome.

    Starlette's TestClient runs background tasks before it returns from the request, so
    by the time the upload response is in hand the deferred parse has already run. One
    read is therefore enough, and a polling loop here would only be pretending to wait
    for something that has already happened.
    """
    resp = client.get(f"/resumes/{resume_id}/status", headers=headers)
    assert resp.status_code == 200
    return resp.json()


def test_upload_resume_success(client, auth_headers, use_fake_ai):
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    pdf_bytes = make_pdf_with_text("Jane Doe - Python developer with SQL experience.")
    resp = client.post(
        "/resumes",
        files={"file": ("resume.pdf", pdf_bytes, "application/pdf")},
        headers=auth_headers,
    )
    assert resp.status_code == 202
    body = resp.json()
    # Accepted without waiting for the parse: the student gets their resume id back in the
    # time a file write takes, not in the time a language model takes.
    assert body["parse_status"] == "processing"
    assert body["analysis"] is None

    settled = _parse_status(client, auth_headers, body["id"])
    assert settled["state"] == "completed"
    assert settled["analysis"]["skills"] == ["Python", "SQL"]
    assert settled["analysis"]["ats_score"] == 72.0


def test_get_my_latest_resume_reflects_uploaded_file_size(client, auth_headers, use_fake_ai):
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))
    pdf_bytes = make_pdf_with_text("Jane Doe resume text for size check.")

    client.post(
        "/resumes",
        files={"file": ("resume.pdf", pdf_bytes, "application/pdf")},
        headers=auth_headers,
    )

    resp = client.get("/resumes/me/latest", headers=auth_headers)
    assert resp.json()["file_size_bytes"] == len(pdf_bytes)


def test_get_my_latest_resume_none_before_upload(client, auth_headers):
    resp = client.get("/resumes/me/latest", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json() is None


def test_get_my_latest_resume_after_upload(client, auth_headers, use_fake_ai):
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))
    upload_id = client.post(
        "/resumes",
        files={"file": ("Jane_Resume.pdf", make_pdf_with_text("resume text"), "application/pdf")},
        headers=auth_headers,
    ).json()["id"]

    resp = client.get("/resumes/me/latest", headers=auth_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == upload_id
    assert body["filename"] == "Jane_Resume.pdf"
    assert body["parse_status"] == "completed"


def test_get_my_latest_resume_returns_the_most_recent(client, auth_headers, use_fake_ai):
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))
    client.post(
        "/resumes",
        files={"file": ("first.pdf", make_pdf_with_text("resume text 1"), "application/pdf")},
        headers=auth_headers,
    )
    second_id = client.post(
        "/resumes",
        files={"file": ("second.pdf", make_pdf_with_text("resume text 2"), "application/pdf")},
        headers=auth_headers,
    ).json()["id"]

    resp = client.get("/resumes/me/latest", headers=auth_headers)
    assert resp.json()["id"] == second_id
    assert resp.json()["filename"] == "second.pdf"


def test_upload_rejects_non_pdf(client, auth_headers, use_fake_ai):
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    resp = client.post(
        "/resumes",
        files={"file": ("resume.txt", b"not a pdf", "text/plain")},
        headers=auth_headers,
    )
    assert resp.status_code == 415


def test_upload_rejects_spoofed_content_type(client, auth_headers, use_fake_ai):
    """Content-Type is entirely client-controlled -- claiming application/pdf on bytes that
    aren't a PDF at all must still be rejected (checked against the actual bytes, not just
    the header the client chose to send)."""
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    resp = client.post(
        "/resumes",
        files={"file": ("resume.pdf", b"this is definitely not a pdf", "application/pdf")},
        headers=auth_headers,
    )
    assert resp.status_code == 415


def test_upload_rejects_unreadable_pdf(client, auth_headers, use_fake_ai):
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    resp = client.post(
        "/resumes",
        files={"file": ("resume.pdf", b"%PDF-not-really-a-pdf", "application/pdf")},
        headers=auth_headers,
    )
    assert resp.status_code == 422


def test_upload_rejects_empty_text_pdf(client, auth_headers, use_fake_ai):
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    resp = client.post(
        "/resumes",
        files={"file": ("resume.pdf", make_empty_pdf(), "application/pdf")},
        headers=auth_headers,
    )
    assert resp.status_code == 422


def test_upload_requires_auth(client):
    resp = client.post(
        "/resumes",
        files={"file": ("resume.pdf", make_pdf_with_text("hello"), "application/pdf")},
    )
    assert resp.status_code == 401


def test_ai_failure_still_creates_resume_with_failed_status(client, auth_headers, use_fake_ai):
    use_fake_ai(FakeAIProvider(should_fail=True))

    resp = client.post(
        "/resumes",
        files={"file": ("resume.pdf", make_pdf_with_text("Some resume text."), "application/pdf")},
        headers=auth_headers,
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["parse_status"] == "processing"

    # A parse that failed must say so rather than leaving the client polling a spinner.
    settled = _parse_status(client, auth_headers, body["id"])
    assert settled["state"] == "failed"
    assert settled["analysis"] is None


def test_get_resume_analysis(client, auth_headers, use_fake_ai):
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    upload_resp = client.post(
        "/resumes",
        files={"file": ("resume.pdf", make_pdf_with_text("Some resume text."), "application/pdf")},
        headers=auth_headers,
    )
    resume_id = upload_resp.json()["id"]

    resp = client.get(f"/resumes/{resume_id}/analysis", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["skills"] == ["Python", "SQL"]


def test_get_resume_analysis_not_found(client, auth_headers):
    resp = client.get("/resumes/999999/analysis", headers=auth_headers)
    assert resp.status_code == 404


def test_delete_resume(client, auth_headers, use_fake_ai):
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    upload_resp = client.post(
        "/resumes",
        files={"file": ("resume.pdf", make_pdf_with_text("Some resume text."), "application/pdf")},
        headers=auth_headers,
    )
    resume_id = upload_resp.json()["id"]

    resp = client.delete(f"/resumes/{resume_id}", headers=auth_headers)
    assert resp.status_code == 204

    assert client.get(f"/resumes/{resume_id}/analysis", headers=auth_headers).status_code == 404
    # Deleting again should 404 -- it's actually gone, not just hidden.
    assert client.delete(f"/resumes/{resume_id}", headers=auth_headers).status_code == 404


def test_delete_resume_not_found(client, auth_headers):
    resp = client.delete("/resumes/999999", headers=auth_headers)
    assert resp.status_code == 404


def test_delete_resume_isolated_per_user(client, auth_headers, use_fake_ai):
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    upload_resp = client.post(
        "/resumes",
        files={"file": ("resume.pdf", make_pdf_with_text("Some resume text."), "application/pdf")},
        headers=auth_headers,
    )
    resume_id = upload_resp.json()["id"]

    client.post("/auth/signup", json={"email": "other-delete@example.com", "password": "supersecret123"})
    other_token = client.post(
        "/auth/login", json={"email": "other-delete@example.com", "password": "supersecret123"}
    ).json()["access_token"]

    resp = client.delete(f"/resumes/{resume_id}", headers={"Authorization": f"Bearer {other_token}"})
    assert resp.status_code == 404
    assert client.get(f"/resumes/{resume_id}/analysis", headers=auth_headers).status_code == 200


def test_get_resume_analysis_isolated_per_user(client, auth_headers, use_fake_ai):
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    upload_resp = client.post(
        "/resumes",
        files={"file": ("resume.pdf", make_pdf_with_text("Some resume text."), "application/pdf")},
        headers=auth_headers,
    )
    resume_id = upload_resp.json()["id"]

    client.post("/auth/signup", json={"email": "other@example.com", "password": "supersecret123"})
    other_token = client.post(
        "/auth/login", json={"email": "other@example.com", "password": "supersecret123"}
    ).json()["access_token"]

    resp = client.get(
        f"/resumes/{resume_id}/analysis", headers={"Authorization": f"Bearer {other_token}"}
    )
    assert resp.status_code == 404


def test_get_resume_file_returns_the_uploaded_pdf(client, auth_headers, use_fake_ai):
    """The app previews the student's own resume, so the bytes must come back unchanged."""
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))
    pdf_bytes = make_pdf_with_text("Jane Doe - Python developer.")

    resume_id = client.post(
        "/resumes",
        files={"file": ("my cv.pdf", pdf_bytes, "application/pdf")},
        headers=auth_headers,
    ).json()["id"]

    resp = client.get(f"/resumes/{resume_id}/file", headers=auth_headers)

    assert resp.status_code == 200
    assert resp.content == pdf_bytes
    assert resp.headers["content-type"] == "application/pdf"
    # Shown in an in-app viewer, not downloaded, and under the student's own filename.
    assert resp.headers["content-disposition"] == 'inline; filename="my cv.pdf"'
    # A resume is personal data: no shared cache may keep a copy.
    assert resp.headers["cache-control"] == "private, no-store"


def test_get_resume_file_requires_auth(client):
    assert client.get("/resumes/1/file").status_code == 401


def test_get_resume_file_not_found(client, auth_headers):
    assert client.get("/resumes/999999/file", headers=auth_headers).status_code == 404


def test_get_resume_file_isolated_per_user(client, auth_headers, use_fake_ai):
    """Another student's resume_id must be indistinguishable from one that never existed."""
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    resume_id = client.post(
        "/resumes",
        files={"file": ("resume.pdf", make_pdf_with_text("Private resume text."), "application/pdf")},
        headers=auth_headers,
    ).json()["id"]

    client.post("/auth/signup", json={"email": "other-file@example.com", "password": "supersecret123"})
    other_token = client.post(
        "/auth/login", json={"email": "other-file@example.com", "password": "supersecret123"}
    ).json()["access_token"]

    resp = client.get(f"/resumes/{resume_id}/file", headers={"Authorization": f"Bearer {other_token}"})

    assert resp.status_code == 404
    # 404, not 403: a 403 would confirm the id exists. And the owner still has access.
    assert b"Private resume" not in resp.content
    assert client.get(f"/resumes/{resume_id}/file", headers=auth_headers).status_code == 200


def test_get_resume_file_header_cannot_be_injected_via_filename(client, auth_headers, use_fake_ai):
    """The filename is student-supplied, so it must not be able to forge a second header."""
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    resume_id = client.post(
        "/resumes",
        files={
            "file": (
                'evil";\r\nX-Injected: yes\r\n.pdf',
                make_pdf_with_text("Resume text."),
                "application/pdf",
            )
        },
        headers=auth_headers,
    ).json()["id"]

    resp = client.get(f"/resumes/{resume_id}/file", headers=auth_headers)

    assert resp.status_code == 200
    assert "x-injected" not in resp.headers
    disposition = resp.headers["content-disposition"]
    assert "\r" not in disposition and "\n" not in disposition
    assert disposition.count('"') == 2


def test_get_resume_file_reports_unavailable_when_storage_fails(client, auth_headers, use_fake_ai, monkeypatch):
    """A readable DB row whose bytes are gone is an outage, not a missing resume -- and the
    error must not leak the storage key."""
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    resume_id = client.post(
        "/resumes",
        files={"file": ("resume.pdf", make_pdf_with_text("Resume text."), "application/pdf")},
        headers=auth_headers,
    ).json()["id"]

    from app.storage import local_provider

    def _boom(self, key):
        raise OSError(f"cannot read {key}")

    monkeypatch.setattr(local_provider.LocalStorageProvider, "load", _boom)

    resp = client.get(f"/resumes/{resume_id}/file", headers=auth_headers)

    assert resp.status_code == 503
    assert "uploads" not in resp.text and ".pdf" not in resp.text


# --- a deletion that could not erase the file ----------------------------------------------
#
# 204 used to mean "the rows are gone", whether or not the file was. These cover what it means
# now, and the one property every failure answer shares: the resume is still there, so the
# client's list is still right and the request can simply be repeated.


class _RefusingStorage:
    """A provider whose erasure always fails with one chosen code."""

    name = "refusing"

    def __init__(self, code):
        self.code = code
        self.deletes = 0

    def identity(self):
        """The *local* provider's destination, because that is where the upload really went.

        This double replaces the provider only for the delete call, after the file has been
        written by the real local provider. Reporting a destination of its own would make every
        test below fail as a destination mismatch -- correctly, since Stage B.2 refuses a
        resume whose recorded destination is not the live one -- and the mismatch would stand
        in for the erasure refusal each test is actually about. Impersonating the real provider
        keeps these tests pointed at `erase`; the mismatch itself is covered on its own, in
        `test_a_resume_stored_elsewhere_is_never_erased_from_here`.

        Taken from the provider rather than hard-coded so that a change to what `local`
        reports cannot silently turn these into mismatch tests again.
        """
        from app.storage.local_provider import LocalStorageProvider

        return LocalStorageProvider().identity()

    def save(self, key, data):
        raise NotImplementedError

    def load(self, key):
        raise NotImplementedError

    def delete(self, key):
        self.deletes += 1

    def erase(self, key):
        from app.storage.provider import StorageError

        raise StorageError("refused", code=self.code)


@pytest.fixture()
def refuse_erasure():
    """Make the delete endpoint's provider refuse, leaving the upload path's provider alone.

    The override is installed only after the resume has been uploaded, so uploads still go to
    the real local provider and the test exercises deletion rather than a broken upload.
    """
    from app.storage.provider import get_storage_provider

    installed = []

    def _refuse(code):
        storage = _RefusingStorage(code)
        app.dependency_overrides[get_storage_provider] = lambda: storage
        installed.append(storage)
        return storage

    yield _refuse
    app.dependency_overrides.pop(get_storage_provider, None)


def _upload(client, auth_headers):
    return client.post(
        "/resumes",
        files={"file": ("resume.pdf", make_pdf_with_text("Some resume text."), "application/pdf")},
        headers=auth_headers,
    ).json()["id"]


@pytest.mark.parametrize("code", ["ObjectLockActive", "LegalHoldActive"])
def test_a_retention_hold_is_a_409_and_the_resume_stays(
    client, auth_headers, use_fake_ai, refuse_erasure, code
):
    """The storage is doing exactly what it was configured to do, so this is a conflict between
    two obligations rather than a fault -- and no retry moves it."""
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))
    resume_id = _upload(client, auth_headers)
    refuse_erasure(code)

    resp = client.delete(f"/resumes/{resume_id}", headers=auth_headers)

    assert resp.status_code == 409
    # The analysis read goes to the database, not to storage, so the refusing override does not
    # affect it -- it is the evidence that the resume and its derived rows both survived.
    assert client.get(f"/resumes/{resume_id}/analysis", headers=auth_headers).status_code == 200


@pytest.mark.parametrize(
    "code", ["NoSuchBucket", "VersioningStateUnknown", "InventoryUnsupported", "AccessDenied"]
)
def test_a_misconfiguration_is_a_500_not_a_503(
    client, auth_headers, use_fake_ai, refuse_erasure, code
):
    """503 would promise it clears by itself. None of these does: each needs somebody to change
    a configuration or a policy."""
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))
    resume_id = _upload(client, auth_headers)
    refuse_erasure(code)

    resp = client.delete(f"/resumes/{resume_id}", headers=auth_headers)

    assert resp.status_code == 500


@pytest.mark.parametrize("code", ["SlowDown", "VersionsRemain", "RequestTimeout", None])
def test_a_transient_failure_is_a_503(client, auth_headers, use_fake_ai, refuse_erasure, code):
    """These do clear by themselves -- a throttle, a transport fault, or a version arriving
    from a concurrent write between the delete and the verification -- so "try again" is
    honest. An unclassified code lands here too, which is the safe default: retryable and
    explicitly unfinished, never a 204."""
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))
    resume_id = _upload(client, auth_headers)
    refuse_erasure(code)

    resp = client.delete(f"/resumes/{resume_id}", headers=auth_headers)

    assert resp.status_code == 503


def test_a_refused_deletion_leaks_no_storage_detail(
    client, auth_headers, use_fake_ai, refuse_erasure
):
    """The body reaches a student. A bucket, an endpoint, an account id or the key -- which is
    a user-scoped path -- would each be a configuration detail in a student-facing message."""
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))
    resume_id = _upload(client, auth_headers)
    refuse_erasure("NoSuchBucket")

    resp = client.delete(f"/resumes/{resume_id}", headers=auth_headers)

    body = resp.text
    for leak in ("NoSuchBucket", "bucket", "s3", "uploads", ".pdf", "VersionId"):
        assert leak not in body, f"the response body names {leak!r}"


def test_a_refused_deletion_never_falls_back_to_delete(
    client, auth_headers, use_fake_ai, refuse_erasure
):
    """A fallback would reinstate the original defect exactly when it matters: the bucket that
    refused the proper erasure would get a delete marker instead."""
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))
    resume_id = _upload(client, auth_headers)
    storage = refuse_erasure("ObjectLockActive")

    client.delete(f"/resumes/{resume_id}", headers=auth_headers)

    assert storage.deletes == 0


def test_the_file_is_really_gone_after_a_204(client, auth_headers, use_fake_ai):
    """204 now means the object was erased and verified absent, not that the rows went. On the
    local provider that is the file not being on disk -- checked directly, because a 404 from
    the read path is exactly the evidence Stage B showed to be worthless."""
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))
    resume_id = _upload(client, auth_headers)
    stored = list(Path(settings.upload_dir).rglob("*.pdf"))
    assert stored, "the upload should have written a file to erase"

    assert client.delete(f"/resumes/{resume_id}", headers=auth_headers).status_code == 204

    assert [p for p in stored if p.exists()] == []


# --- storage was reconfigured after the upload ---------------------------------------------
#
# The case Stage B could not see. Its identity guard compared the destination recorded on a
# deletion *job* against the live provider, which closes the window between a deletion request
# and the worker running it. A resume's file was written long before either, so the window that
# actually matters runs from the upload to now -- and across it, `get_storage_provider()`
# rebuilds the provider from whatever settings say today.


class _ElsewhereStorage:
    """A provider pointing at a different bucket than the one that holds the file.

    Deliberately able to erase and to delete, and to record both. The point is not that it
    fails -- it would happily succeed, which is the danger. A key that is absent from the wrong
    bucket is an idempotent success, so without the guard this reports a clean erasure, the
    rows are deleted, and the object stays in the original bucket with nothing left pointing
    at it.
    """

    name = "s3"

    def __init__(self):
        self.erased = []
        self.deletes = 0

    def identity(self):
        from app.storage.identity import StorageIdentity

        return StorageIdentity(
            provider="s3", bucket="bucket-b", endpoint="https://s3.example.com"
        )

    def save(self, key, data):
        raise NotImplementedError

    def load(self, key):
        raise NotImplementedError

    def delete(self, key):
        self.deletes += 1

    def erase(self, key):
        from app.storage import erasure

        self.erased.append(key)
        return erasure.ErasureOutcome(
            versioning=erasure.VERSIONING_NONE,
            verified_by=erasure.VERIFIED_BY_ABSENCE_WITHOUT_HISTORY,
            versions_deleted=1,
        )


@pytest.fixture()
def point_elsewhere():
    """Swap in a provider for a different bucket, after the upload has already happened."""
    from app.storage.provider import get_storage_provider

    storage = _ElsewhereStorage()

    def _swap():
        app.dependency_overrides[get_storage_provider] = lambda: storage
        return storage

    yield _swap
    app.dependency_overrides.pop(get_storage_provider, None)


def test_a_resume_stored_elsewhere_is_never_erased_from_here(
    client, auth_headers, use_fake_ai, point_elsewhere
):
    """Bucket A to bucket B. The resume stays, its file stays, and -- the assertion that
    matters -- `erase` is never reached, so no delete marker is written into the wrong bucket
    and nothing is reported as deleted that was not."""
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))
    resume_id = _upload(client, auth_headers)
    stored = list(Path(settings.upload_dir).rglob("*.pdf"))
    assert stored, "the upload should have written a file"
    storage = point_elsewhere()

    resp = client.delete(f"/resumes/{resume_id}", headers=auth_headers)

    assert resp.status_code == 500
    assert storage.erased == [], "the wrong bucket must not be touched at all"
    assert storage.deletes == 0, "and certainly not through the old delete path"
    assert [p for p in stored if p.exists()] == stored, "the real file is still where it was"


def test_a_resume_stored_elsewhere_is_not_downloaded_from_here(
    client, auth_headers, use_fake_ai, point_elsewhere
):
    """A read from the wrong bucket almost always 404s, because the key is a random path --
    which would tell the student their resume is lost when it is not. The one case that does
    not 404 is worse: it returns an object that is not the one asked for. Refused either way,
    and explicitly not as a 404 or a 503."""
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))
    resume_id = _upload(client, auth_headers)
    point_elsewhere()

    resp = client.get(f"/resumes/{resume_id}/file", headers=auth_headers)

    assert resp.status_code == 500
    for leak in ("bucket-b", "s3.example.com", "resumes/", ".pdf"):
        assert leak not in resp.text, f"the response body names {leak!r}"


def test_a_reconfigured_destination_leaks_nothing_about_either_bucket(
    client, auth_headers, use_fake_ai, point_elsewhere
):
    """Both destinations are configuration. Neither belongs in a student-facing body, and the
    recorded one is not the live process's to disclose either."""
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))
    resume_id = _upload(client, auth_headers)
    point_elsewhere()

    body = client.delete(f"/resumes/{resume_id}", headers=auth_headers).text

    for leak in ("bucket-b", "s3.example.com", "local", "StorageIdentityMismatch", "uploads"):
        assert leak not in body, f"the response body names {leak!r}"


# ==========================================================================================
# Phase R1: resume reliability, resource bounds & upload safety
# ==========================================================================================


def test_upload_rejects_a_pdf_with_too_many_pages(client, auth_headers, use_fake_ai, monkeypatch):
    monkeypatch.setattr(settings, "resume_max_pdf_pages", 3)
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    resp = client.post(
        "/resumes",
        files={"file": ("resume.pdf", make_pdf_with_pages(4), "application/pdf")},
        headers=auth_headers,
    )

    assert resp.status_code == 422
    assert "4" in resp.text and "3" in resp.text
    # No Resume row survives a refused upload.
    assert client.get("/resumes/me/latest", headers=auth_headers).json() is None


def test_upload_accepts_a_pdf_at_exactly_the_page_limit(client, auth_headers, use_fake_ai, monkeypatch):
    monkeypatch.setattr(settings, "resume_max_pdf_pages", 3)
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    resp = client.post(
        "/resumes",
        files={"file": ("resume.pdf", make_pdf_with_pages(3, text="Resume content here"), "application/pdf")},
        headers=auth_headers,
    )

    assert resp.status_code == 202
    assert _parse_status(client, auth_headers, resp.json()["id"])["state"] == "completed"


def test_upload_rejects_an_encrypted_pdf(client, auth_headers, use_fake_ai):
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    resp = client.post(
        "/resumes",
        files={"file": ("resume.pdf", make_encrypted_pdf(), "application/pdf")},
        headers=auth_headers,
    )

    assert resp.status_code == 422
    assert client.get("/resumes/me/latest", headers=auth_headers).json() is None


def test_upload_rejects_a_malformed_pdf_without_leaking_detail(client, auth_headers, use_fake_ai):
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    resp = client.post(
        "/resumes",
        files={"file": ("resume.pdf", make_malformed_pdf(), "application/pdf")},
        headers=auth_headers,
    )

    assert resp.status_code == 422
    for leak in ("Traceback", ".py", "fitz", "MuPDF"):
        assert leak not in resp.text, f"the response body names {leak!r}"


def test_upload_refuses_once_the_profile_resume_cap_is_reached(
    client, auth_headers, use_fake_ai, monkeypatch
):
    monkeypatch.setattr(settings, "resume_max_per_profile", 2)
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    for i in range(2):
        resp = client.post(
            "/resumes",
            files={"file": (f"resume{i}.pdf", make_pdf_with_text(f"Resume version {i}"), "application/pdf")},
            headers=auth_headers,
        )
        assert resp.status_code == 202

    third = client.post(
        "/resumes",
        files={"file": ("resume2.pdf", make_pdf_with_text("Resume version 2"), "application/pdf")},
        headers=auth_headers,
    )
    assert third.status_code == 409
    assert "2" in third.text


def test_a_second_students_uploads_are_not_blocked_by_the_firsts_cap(
    client, auth_headers, use_fake_ai, monkeypatch
):
    monkeypatch.setattr(settings, "resume_max_per_profile", 1)
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    first_student = auth_headers
    client.post("/auth/signup", json={"email": "resume2@example.com", "password": "supersecret123"})
    second_token = client.post(
        "/auth/login", json={"email": "resume2@example.com", "password": "supersecret123"}
    ).json()["access_token"]
    second_student = {"Authorization": f"Bearer {second_token}"}

    assert client.post(
        "/resumes",
        files={"file": ("resume.pdf", make_pdf_with_text("Student one"), "application/pdf")},
        headers=first_student,
    ).status_code == 202
    assert client.post(
        "/resumes",
        files={"file": ("resume.pdf", make_pdf_with_text("Student one again"), "application/pdf")},
        headers=first_student,
    ).status_code == 409

    # Student two has used none of their own allowance and is unaffected.
    assert client.post(
        "/resumes",
        files={"file": ("resume.pdf", make_pdf_with_text("Student two"), "application/pdf")},
        headers=second_student,
    ).status_code == 202


def test_deleting_a_resume_frees_a_slot_for_another_upload(client, auth_headers, use_fake_ai, monkeypatch):
    monkeypatch.setattr(settings, "resume_max_per_profile", 1)
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    first = client.post(
        "/resumes",
        files={"file": ("resume.pdf", make_pdf_with_text("First version"), "application/pdf")},
        headers=auth_headers,
    )
    assert first.status_code == 202
    resume_id = first.json()["id"]

    blocked = client.post(
        "/resumes",
        files={"file": ("resume.pdf", make_pdf_with_text("Second version"), "application/pdf")},
        headers=auth_headers,
    )
    assert blocked.status_code == 409

    assert client.delete(f"/resumes/{resume_id}", headers=auth_headers).status_code == 204

    after_delete = client.post(
        "/resumes",
        files={"file": ("resume.pdf", make_pdf_with_text("Second version"), "application/pdf")},
        headers=auth_headers,
    )
    assert after_delete.status_code == 202


def test_a_replayed_upload_does_not_consume_a_second_slot(client, auth_headers, use_fake_ai, monkeypatch):
    """The idempotency layer (app/services/idempotency.py), not the slot cap itself, is what
    makes a retried upload free: a true replay (same Idempotency-Key, same bytes) never
    re-enters process_resume_upload at all, so it never calls claim_resume_slot a second time."""
    monkeypatch.setattr(settings, "resume_max_per_profile", 1)
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))
    pdf_bytes = make_pdf_with_text("Idempotent upload")

    first = client.post(
        "/resumes",
        files={"file": ("resume.pdf", pdf_bytes, "application/pdf")},
        headers={**auth_headers, "Idempotency-Key": "retry-test-key-001"},
    )
    assert first.status_code == 202
    first_id = first.json()["id"]

    replay = client.post(
        "/resumes",
        files={"file": ("resume.pdf", pdf_bytes, "application/pdf")},
        headers={**auth_headers, "Idempotency-Key": "retry-test-key-001"},
    )
    assert replay.status_code == 202
    assert replay.json()["id"] == first_id

    # The cap (1) was never actually exceeded by the replay: a genuinely new upload is still
    # refused, proving exactly one slot -- not zero, not two -- was ever spent.
    second = client.post(
        "/resumes",
        files={"file": ("resume.pdf", make_pdf_with_text("A genuinely different resume"), "application/pdf")},
        headers=auth_headers,
    )
    assert second.status_code == 409


# --- Phase M2: DOCX resume ingestion, mirroring the PDF tests above -------------------------


def test_upload_docx_resume_success(client, auth_headers, use_fake_ai):
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    docx_bytes = make_minimal_docx(("Jane Doe - Python developer with SQL experience.",))
    resp = client.post(
        "/resumes",
        files={"file": ("resume.docx", docx_bytes, _DOCX_CONTENT_TYPE)},
        headers=auth_headers,
    )
    assert resp.status_code == 202
    body = resp.json()
    # Accepted without waiting for the parse: the student gets their resume id back in the
    # time a file write takes, not in the time a language model takes.
    assert body["parse_status"] == "processing"
    assert body["analysis"] is None

    settled = _parse_status(client, auth_headers, body["id"])
    assert settled["state"] == "completed"
    assert settled["analysis"]["skills"] == ["Python", "SQL"]
    assert settled["analysis"]["ats_score"] == 72.0


def test_upload_docx_with_list_and_table_content_is_parsed_through_to_completion(
    client, auth_headers, use_fake_ai
):
    """Not a re-test of extraction correctness (tests/unit/test_resume_docx_parsing_bounds.py
    already proves that) -- this proves the richer document shapes flow all the way through
    the real upload route without the lifecycle itself choking on them."""
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    resp = client.post(
        "/resumes",
        files={
            "file": (
                "resume.docx",
                make_docx_with_table((("Skill", "Level"), ("Python", "5 years"))),
                _DOCX_CONTENT_TYPE,
            )
        },
        headers=auth_headers,
    )
    assert resp.status_code == 202
    assert _parse_status(client, auth_headers, resp.json()["id"])["state"] == "completed"


def test_pdf_and_docx_uploads_share_the_same_per_profile_slot_cap(
    client, auth_headers, use_fake_ai, monkeypatch
):
    monkeypatch.setattr(settings, "resume_max_per_profile", 2)
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    first = client.post(
        "/resumes",
        files={"file": ("resume.pdf", make_pdf_with_text("PDF resume"), "application/pdf")},
        headers=auth_headers,
    )
    assert first.status_code == 202

    second = client.post(
        "/resumes",
        files={"file": ("resume.docx", make_minimal_docx(("DOCX resume",)), _DOCX_CONTENT_TYPE)},
        headers=auth_headers,
    )
    assert second.status_code == 202

    third = client.post(
        "/resumes",
        files={"file": ("resume2.docx", make_minimal_docx(("One too many",)), _DOCX_CONTENT_TYPE)},
        headers=auth_headers,
    )
    assert third.status_code == 409


def test_upload_rejects_a_docx_that_is_not_actually_a_zip(client, auth_headers, use_fake_ai):
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    resp = client.post(
        "/resumes",
        files={"file": ("resume.docx", b"not a zip at all", _DOCX_CONTENT_TYPE)},
        headers=auth_headers,
    )
    assert resp.status_code == 415


def test_upload_rejects_spoofed_docx_content_type(client, auth_headers, use_fake_ai):
    """Content-Type is client-controlled -- claiming the DOCX media type on bytes that are
    not a ZIP at all must still be refused against the actual bytes."""
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    resp = client.post(
        "/resumes",
        files={"file": ("resume.docx", b"this is definitely not a docx", _DOCX_CONTENT_TYPE)},
        headers=auth_headers,
    )
    assert resp.status_code == 415


def test_upload_rejects_an_unreadable_docx_zip(client, auth_headers, use_fake_ai):
    """Clears the magic-byte sniff (real ZIP local-file-header signature) but has no valid
    structure after it -- refused deeper in, as a 422 rather than a 415, mirroring how an
    unreadable-but-PDF-magic'd PDF is already treated."""
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    resp = client.post(
        "/resumes",
        files={"file": ("resume.docx", make_malformed_docx_zip(), _DOCX_CONTENT_TYPE)},
        headers=auth_headers,
    )
    assert resp.status_code == 422


def test_upload_rejects_a_docx_missing_its_document_part(client, auth_headers, use_fake_ai):
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    resp = client.post(
        "/resumes",
        files={"file": ("resume.docx", make_docx_missing_document_part(), _DOCX_CONTENT_TYPE)},
        headers=auth_headers,
    )
    assert resp.status_code == 422


def test_upload_rejects_a_docx_whose_content_types_do_not_declare_a_word_document(
    client, auth_headers, use_fake_ai
):
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    resp = client.post(
        "/resumes",
        files={
            "file": ("resume.docx", make_docx_wrong_content_type_declaration(), _DOCX_CONTENT_TYPE)
        },
        headers=auth_headers,
    )
    assert resp.status_code == 422


def test_upload_rejects_a_docx_with_duplicate_document_part_entries(client, auth_headers, use_fake_ai):
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    resp = client.post(
        "/resumes",
        files={"file": ("resume.docx", make_docx_with_duplicate_entries(), _DOCX_CONTENT_TYPE)},
        headers=auth_headers,
    )
    assert resp.status_code == 422


def test_upload_rejects_an_encrypted_docx(client, auth_headers, use_fake_ai):
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    resp = client.post(
        "/resumes",
        files={"file": ("resume.docx", make_docx_with_encrypted_entry(), _DOCX_CONTENT_TYPE)},
        headers=auth_headers,
    )
    assert resp.status_code == 422


def test_upload_rejects_an_image_only_docx_with_an_ocr_explanation(client, auth_headers, use_fake_ai):
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    resp = client.post(
        "/resumes",
        files={"file": ("resume.docx", make_docx_image_only(), _DOCX_CONTENT_TYPE)},
        headers=auth_headers,
    )
    assert resp.status_code == 422
    assert "OCR" in resp.json()["detail"]


def test_ai_failure_still_creates_docx_resume_with_failed_status(client, auth_headers, use_fake_ai):
    use_fake_ai(FakeAIProvider(should_fail=True))

    resp = client.post(
        "/resumes",
        files={"file": ("resume.docx", make_minimal_docx(("Some resume text.",)), _DOCX_CONTENT_TYPE)},
        headers=auth_headers,
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["parse_status"] == "processing"

    # A parse that failed must say so rather than leaving the client polling a spinner.
    settled = _parse_status(client, auth_headers, body["id"])
    assert settled["state"] == "failed"
    assert settled["analysis"] is None


def test_get_resume_file_returns_the_uploaded_docx_with_its_own_media_type(
    client, auth_headers, use_fake_ai
):
    """The download route must not hardcode the PDF media type -- a DOCX resume must come
    back labelled (and byte-identical) as a DOCX, not mislabelled as a PDF the in-app viewer
    would then fail to render."""
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))
    docx_bytes = make_docx_with_hyperlink("my-portfolio.example")

    resume_id = client.post(
        "/resumes",
        files={"file": ("my cv.docx", docx_bytes, _DOCX_CONTENT_TYPE)},
        headers=auth_headers,
    ).json()["id"]

    resp = client.get(f"/resumes/{resume_id}/file", headers=auth_headers)

    assert resp.status_code == 200
    assert resp.content == docx_bytes
    assert resp.headers["content-type"] == _DOCX_CONTENT_TYPE
    assert resp.headers["content-disposition"] == 'inline; filename="my cv.docx"'


def test_delete_docx_resume(client, auth_headers, use_fake_ai):
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))

    upload_resp = client.post(
        "/resumes",
        files={"file": ("resume.docx", make_minimal_docx(("Some resume text.",)), _DOCX_CONTENT_TYPE)},
        headers=auth_headers,
    )
    resume_id = upload_resp.json()["id"]

    resp = client.delete(f"/resumes/{resume_id}", headers=auth_headers)
    assert resp.status_code == 204
    assert client.get(f"/resumes/{resume_id}/analysis", headers=auth_headers).status_code == 404


def test_a_replayed_docx_upload_does_not_consume_a_second_slot(
    client, auth_headers, use_fake_ai, monkeypatch
):
    monkeypatch.setattr(settings, "resume_max_per_profile", 1)
    use_fake_ai(FakeAIProvider(parsed=SAMPLE_PARSED_RESUME))
    docx_bytes = make_docx_with_list_items(("Idempotent upload",))

    first = client.post(
        "/resumes",
        files={"file": ("resume.docx", docx_bytes, _DOCX_CONTENT_TYPE)},
        headers={**auth_headers, "Idempotency-Key": "docx-retry-test-key-001"},
    )
    assert first.status_code == 202
    first_id = first.json()["id"]

    replay = client.post(
        "/resumes",
        files={"file": ("resume.docx", docx_bytes, _DOCX_CONTENT_TYPE)},
        headers={**auth_headers, "Idempotency-Key": "docx-retry-test-key-001"},
    )
    assert replay.status_code == 202
    assert replay.json()["id"] == first_id
