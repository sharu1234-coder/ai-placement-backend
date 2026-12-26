"""TALVIORA AI M4 Job Hunt OS -- Companies, Recruiter Contacts, and JobApplication API.

Ownership is resolved server-side and every linked resource (company, resume, job
description, ATS analysis, job listing) is independently ownership-validated before its id is
stored (Phase 1 Revision 1 correction 6) -- the cross-account tests below prove that directly,
the same way tests/api/test_cross_account_isolation.py proves it for the rest of this app.
"""

import pytest

from app.api.deps import get_db
from app.main import app
from app.models.job_description import JobDescription
from app.models.job_listing import JobListing
from app.models.job_resume_analysis import JobResumeAnalysis
from app.models.resume import Resume
from app.models.user import User
from app.services.profile_service import get_or_create_profile


def _session():
    return next(app.dependency_overrides[get_db]())


def _profile_id_for(email: str) -> int:
    session = _session()
    user = session.query(User).filter(User.email == email).first()
    return get_or_create_profile(session, user).id


@pytest.fixture()
def auth_headers(client):
    client.post("/auth/signup", json={"email": "hunter@example.com", "password": "supersecret123"})
    token = client.post(
        "/auth/login", json={"email": "hunter@example.com", "password": "supersecret123"}
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def other_auth_headers(client):
    client.post("/auth/signup", json={"email": "other-hunter@example.com", "password": "supersecret123"})
    token = client.post(
        "/auth/login", json={"email": "other-hunter@example.com", "password": "supersecret123"}
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _create_application(client, headers, **overrides):
    payload = {"role_title": "Backend Engineer", "company_name": "Acme Corp"}
    payload.update(overrides)
    return client.post("/job-applications", json=payload, headers=headers)


class TestCompanies:
    def test_create_list_get_update_delete(self, client, auth_headers):
        created = client.post(
            "/companies", json={"name": "Acme Corp", "website": "https://acme.example.com"}, headers=auth_headers
        )
        assert created.status_code == 201
        company_id = created.json()["id"]

        listed = client.get("/companies", headers=auth_headers)
        assert listed.status_code == 200
        assert any(c["id"] == company_id for c in listed.json())

        got = client.get(f"/companies/{company_id}", headers=auth_headers)
        assert got.status_code == 200
        assert got.json()["name"] == "Acme Corp"

        updated = client.patch(f"/companies/{company_id}", json={"industry": "Fintech"}, headers=auth_headers)
        assert updated.status_code == 200
        assert updated.json()["industry"] == "Fintech"

        deleted = client.delete(f"/companies/{company_id}", headers=auth_headers)
        assert deleted.status_code == 204
        assert client.get(f"/companies/{company_id}", headers=auth_headers).status_code == 404

    def test_an_invalid_website_is_refused_with_422(self, client, auth_headers):
        resp = client.post("/companies", json={"name": "Acme", "website": "javascript:alert(1)"}, headers=auth_headers)
        assert resp.status_code == 422

    def test_another_students_company_is_a_404_not_a_403(self, client, auth_headers, other_auth_headers):
        mine = client.post("/companies", json={"name": "Mine"}, headers=auth_headers).json()
        resp = client.get(f"/companies/{mine['id']}", headers=other_auth_headers)
        assert resp.status_code == 404
        resp = client.patch(f"/companies/{mine['id']}", json={"name": "Hijacked"}, headers=other_auth_headers)
        assert resp.status_code == 404
        resp = client.delete(f"/companies/{mine['id']}", headers=other_auth_headers)
        assert resp.status_code == 404


class TestRecruiterContacts:
    def test_create_requires_owned_company(self, client, auth_headers, other_auth_headers):
        theirs = client.post("/companies", json={"name": "Theirs"}, headers=other_auth_headers).json()
        resp = client.post(
            "/recruiter-contacts",
            json={"name": "Jamie Recruiter", "company_id": theirs["id"]},
            headers=auth_headers,
        )
        assert resp.status_code == 404

    def test_create_list_get_update_delete(self, client, auth_headers):
        company = client.post("/companies", json={"name": "Acme"}, headers=auth_headers).json()
        created = client.post(
            "/recruiter-contacts",
            json={"name": "Jamie Recruiter", "company_id": company["id"], "email": "jamie@acme.example.com"},
            headers=auth_headers,
        )
        assert created.status_code == 201
        contact_id = created.json()["id"]

        listed = client.get("/recruiter-contacts", params={"company_id": company["id"]}, headers=auth_headers)
        assert listed.status_code == 200
        assert len(listed.json()) == 1

        updated = client.patch(
            f"/recruiter-contacts/{contact_id}", json={"role_title": "Senior Recruiter"}, headers=auth_headers
        )
        assert updated.status_code == 200
        assert updated.json()["role_title"] == "Senior Recruiter"

        deleted = client.delete(f"/recruiter-contacts/{contact_id}", headers=auth_headers)
        assert deleted.status_code == 204


class TestJobApplicationCreate:
    def test_minimal_manual_application(self, client, auth_headers):
        resp = _create_application(client, auth_headers)
        assert resp.status_code == 201
        body = resp.json()
        assert body["status"] == "saved"
        assert body["source"] == "manual"
        assert body["applied_at"] is None

    def test_creating_directly_into_applied_sets_applied_at(self, client, auth_headers):
        resp = _create_application(client, auth_headers, status="applied")
        assert resp.status_code == 201
        assert resp.json()["applied_at"] is not None

    def test_an_invalid_job_url_is_refused_with_422(self, client, auth_headers):
        resp = _create_application(client, auth_headers, job_url="javascript:alert(1)")
        assert resp.status_code == 422

    def test_company_id_must_be_owned_by_the_caller(self, client, auth_headers, other_auth_headers):
        theirs = client.post("/companies", json={"name": "Theirs"}, headers=other_auth_headers).json()
        resp = _create_application(client, auth_headers, company_id=theirs["id"])
        assert resp.status_code == 404

    def test_resume_id_must_be_owned_by_the_caller(self, client, auth_headers, other_auth_headers):
        client.post("/auth/login", json={"email": "other-hunter@example.com", "password": "supersecret123"})
        other_profile_id = _profile_id_for("other-hunter@example.com")
        session = _session()
        resume = Resume(profile_id=other_profile_id, file_path="resumes/x.pdf", raw_text="dummy")
        session.add(resume)
        session.commit()
        session.refresh(resume)

        resp = _create_application(client, auth_headers, resume_id=resume.id)
        assert resp.status_code == 404

    def test_job_description_with_no_owner_is_unlinkable_by_anyone(self, client, auth_headers):
        """job_descriptions.profile_id is nullable (Phase 1 Revision 1 correction 6) -- a NULL
        owner is nobody's to link, never treated as 'no restriction'."""
        session = _session()
        jd = JobDescription(profile_id=None, raw_text="We need a backend engineer.")
        session.add(jd)
        session.commit()
        session.refresh(jd)

        resp = _create_application(client, auth_headers, job_description_id=jd.id)
        assert resp.status_code == 404

    def test_job_resume_analysis_must_be_owned_by_the_caller(self, client, auth_headers, other_auth_headers):
        other_profile_id = _profile_id_for("other-hunter@example.com")
        session = _session()
        analysis = JobResumeAnalysis(
            profile_id=other_profile_id,
            resume_label="resume.pdf",
            scoring_version="v1",
            resume_snapshot={},
            jd_snapshot={},
            job_match_matching_skills=[],
            job_match_missing_skills=[],
            requirement_matches=[],
            date_intelligence=[],
            date_overlaps=[],
            recommendations=[],
        )
        session.add(analysis)
        session.commit()
        session.refresh(analysis)

        resp = _create_application(client, auth_headers, job_resume_analysis_id=analysis.id)
        assert resp.status_code == 404

    def test_a_manually_entered_listing_belonging_to_another_student_is_invisible(
        self, client, auth_headers, other_auth_headers
    ):
        other_profile_id = _profile_id_for("other-hunter@example.com")
        session = _session()
        listing = JobListing(
            provider="manual",
            provider_job_id="abc123",
            title="Backend Engineer",
            created_by_profile_id=other_profile_id,
        )
        session.add(listing)
        session.commit()
        session.refresh(listing)

        resp = _create_application(client, auth_headers, job_listing_id=listing.id)
        assert resp.status_code == 404

    def test_a_public_provider_listing_is_visible_to_everyone(self, client, auth_headers):
        session = _session()
        listing = JobListing(provider="adzuna", provider_job_id="xyz789", title="Data Analyst")
        session.add(listing)
        session.commit()
        session.refresh(listing)

        resp = _create_application(client, auth_headers, job_listing_id=listing.id, source="job_listing")
        assert resp.status_code == 201
        assert resp.json()["job_listing_id"] == listing.id

    def test_a_second_active_application_against_the_same_listing_is_a_409(self, client, auth_headers):
        session = _session()
        listing = JobListing(provider="adzuna", provider_job_id="dup-1", title="Data Analyst")
        session.add(listing)
        session.commit()
        session.refresh(listing)

        first = _create_application(client, auth_headers, job_listing_id=listing.id)
        assert first.status_code == 201

        second = _create_application(client, auth_headers, job_listing_id=listing.id)
        assert second.status_code == 409
        assert second.json()["detail"]["existing_application_id"] == first.json()["id"]

    def test_reapplication_is_allowed_once_the_prior_one_is_withdrawn(self, client, auth_headers):
        session = _session()
        listing = JobListing(provider="adzuna", provider_job_id="dup-2", title="Data Analyst")
        session.add(listing)
        session.commit()
        session.refresh(listing)

        first = _create_application(client, auth_headers, job_listing_id=listing.id, status="applied")
        application_id = first.json()["id"]
        withdraw = client.post(
            f"/job-applications/{application_id}/status", json={"to_status": "withdrawn"}, headers=auth_headers
        )
        assert withdraw.status_code == 200

        second = _create_application(client, auth_headers, job_listing_id=listing.id)
        assert second.status_code == 201
        assert second.json()["id"] != application_id


class TestJobApplicationLifecycle:
    def test_get_update_list_and_cross_account_404(self, client, auth_headers, other_auth_headers):
        application_id = _create_application(client, auth_headers).json()["id"]

        got = client.get(f"/job-applications/{application_id}", headers=auth_headers)
        assert got.status_code == 200

        updated = client.patch(
            f"/job-applications/{application_id}", json={"notes": "Referred by a friend"}, headers=auth_headers
        )
        assert updated.status_code == 200
        assert updated.json()["notes"] == "Referred by a friend"

        listed = client.get("/job-applications", headers=auth_headers)
        assert any(a["id"] == application_id for a in listed.json())

        assert client.get(f"/job-applications/{application_id}", headers=other_auth_headers).status_code == 404
        assert (
            client.patch(
                f"/job-applications/{application_id}", json={"notes": "hijacked"}, headers=other_auth_headers
            ).status_code
            == 404
        )

    def test_status_endpoint_is_the_only_way_status_changes(self, client, auth_headers):
        application_id = _create_application(client, auth_headers).json()["id"]
        # JobApplicationUpdate has no status field at all -- extra keys are ignored by FastAPI's
        # request-model parsing, so this proves PATCH cannot smuggle a status change through.
        client.patch(f"/job-applications/{application_id}", json={"status": "offer"}, headers=auth_headers)
        unchanged = client.get(f"/job-applications/{application_id}", headers=auth_headers)
        assert unchanged.json()["status"] == "saved"

    def test_an_invalid_transition_is_a_409_naming_the_valid_set(self, client, auth_headers):
        application_id = _create_application(client, auth_headers).json()["id"]
        resp = client.post(
            f"/job-applications/{application_id}/status", json={"to_status": "offer"}, headers=auth_headers
        )
        assert resp.status_code == 409
        assert "saved" in resp.json()["detail"]

    def test_moving_to_applied_sets_applied_at_exactly_once(self, client, auth_headers):
        application_id = _create_application(client, auth_headers).json()["id"]
        first = client.post(
            f"/job-applications/{application_id}/status", json={"to_status": "applied"}, headers=auth_headers
        )
        applied_at = first.json()["applied_at"]
        assert applied_at is not None

        client.post(
            f"/job-applications/{application_id}/status", json={"to_status": "on_hold"}, headers=auth_headers
        )
        back = client.post(
            f"/job-applications/{application_id}/status", json={"to_status": "applied"}, headers=auth_headers
        )
        assert back.status_code == 200
        assert back.json()["applied_at"] == applied_at

    def test_status_history_is_append_only_and_in_order(self, client, auth_headers):
        application_id = _create_application(client, auth_headers).json()["id"]
        client.post(f"/job-applications/{application_id}/status", json={"to_status": "applied"}, headers=auth_headers)
        client.post(
            f"/job-applications/{application_id}/status", json={"to_status": "interview"}, headers=auth_headers
        )

        history = client.get(f"/job-applications/{application_id}/status-history", headers=auth_headers)
        assert history.status_code == 200
        events = history.json()
        assert [e["to_status"] for e in events] == ["saved", "applied", "interview"]
        assert events[0]["from_status"] is None
        assert events[1]["from_status"] == "saved"

    def test_a_same_status_transition_is_a_no_op_and_writes_no_new_event(self, client, auth_headers):
        application_id = _create_application(client, auth_headers).json()["id"]
        client.post(f"/job-applications/{application_id}/status", json={"to_status": "saved"}, headers=auth_headers)
        history = client.get(f"/job-applications/{application_id}/status-history", headers=auth_headers)
        assert len(history.json()) == 1

    def test_delete_reports_deleted_reminder_ids_and_removes_the_application(self, client, auth_headers):
        application_id = _create_application(client, auth_headers).json()["id"]
        resp = client.delete(f"/job-applications/{application_id}", headers=auth_headers)
        assert resp.status_code == 200
        # M4 Phase 3 added deleted_interview_ids (additive) so a device can cancel interview
        # alarms too; the non-empty case is in test_job_application_reminders.py.
        assert resp.json() == {"deleted_reminder_ids": [], "deleted_interview_ids": []}
        assert client.get(f"/job-applications/{application_id}", headers=auth_headers).status_code == 404

    def test_deleting_another_students_application_is_a_404(self, client, auth_headers, other_auth_headers):
        application_id = _create_application(client, auth_headers).json()["id"]
        resp = client.delete(f"/job-applications/{application_id}", headers=other_auth_headers)
        assert resp.status_code == 404
