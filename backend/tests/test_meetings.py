from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.system import AuditLog
from tests.conftest import register_and_login


def test_meeting_access_control_and_gdpr_delete(
    client: TestClient, db_session: Session
) -> None:
    owner_user, owner_token = register_and_login(client, email="lead@nure.ua")
    viewer_user, viewer_token = register_and_login(
        client, email="viewer@nure.ua", role="participant"
    )
    outsider_user, outsider_token = register_and_login(
        client, email="outsider@nure.ua", role="participant"
    )

    owner_headers = {"Authorization": f"Bearer {owner_token}"}
    viewer_headers = {"Authorization": f"Bearer {viewer_token}"}
    outsider_headers = {"Authorization": f"Bearer {outsider_token}"}

    # Participant cannot create new meetings (only organizer or admin)
    denied_create = client.post(
        "/api/v1/meetings",
        headers=viewer_headers,
        json={"title": "Unauthorized Meeting", "language": "uk"},
    )
    assert denied_create.status_code == 403

    created = client.post(
        "/api/v1/meetings",
        headers=owner_headers,
        json={"title": "Architecture Review", "language": "uk"},
    )
    assert created.status_code == 201, created.text
    meeting_id = created.json()["id"]

    # Private meeting is hidden from non-participants
    assert client.get(f"/api/v1/meetings/{meeting_id}", headers=outsider_headers).status_code == 403
    assert client.get("/api/v1/meetings", headers=outsider_headers).json() == []

    # Owner cannot add themselves as a meeting participant
    owner_as_part = client.post(
        f"/api/v1/meetings/{meeting_id}/participants",
        headers=owner_headers,
        json={"user_id": owner_user["id"], "access_level": "editor"},
    )
    assert owner_as_part.status_code == 409
    assert owner_as_part.json()["error_code"] == "owner_already_has_access"

    # Grant viewer access to viewer_user
    add_part = client.post(
        f"/api/v1/meetings/{meeting_id}/participants",
        headers=owner_headers,
        json={"user_id": viewer_user["id"], "access_level": "viewer"},
    )
    assert add_part.status_code == 201
    assert client.get(f"/api/v1/meetings/{meeting_id}", headers=viewer_headers).status_code == 200

    # Viewer cannot edit or delete meeting
    assert (
        client.patch(
            f"/api/v1/meetings/{meeting_id}",
            headers=viewer_headers,
            json={"title": "Hacked"},
        ).status_code
        == 403
    )
    assert client.delete(f"/api/v1/meetings/{meeting_id}", headers=viewer_headers).status_code == 403

    # Owner performs full GDPR delete -> audit log entry created and meeting gone
    deleted = client.delete(f"/api/v1/meetings/{meeting_id}", headers=owner_headers)
    assert deleted.status_code == 204
    assert client.get(f"/api/v1/meetings/{meeting_id}", headers=owner_headers).status_code == 404

    audit = db_session.scalar(
        select(AuditLog).where(AuditLog.action == "meeting.gdpr_delete")
    )
    assert audit is not None
    assert str(audit.entity_id) == meeting_id
    assert str(audit.user_id) == owner_user["id"]
