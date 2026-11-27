import hashlib
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.core.storage import LocalFileStorage
from tests.conftest import register_and_login


def test_task_approval_workflow_and_whiteboard_photo_markers(
    client: TestClient, tmp_storage: LocalFileStorage
) -> None:
    _, owner_token = register_and_login(client, email="pm@nure.ua")
    assignee_user, assignee_token = register_and_login(
        client, email="dev@nure.ua", role="participant"
    )
    owner_headers = {"Authorization": f"Bearer {owner_token}"}
    assignee_headers = {"Authorization": f"Bearer {assignee_token}"}

    meeting = client.post(
        "/api/v1/meetings",
        headers=owner_headers,
        json={"title": "Design & Task Allocation"},
    ).json()
    meeting_id = meeting["id"]

    # Non-participant cannot be assigned a task until granted access to the meeting
    denied_assign = client.post(
        f"/api/v1/meetings/{meeting_id}/tasks",
        headers=owner_headers,
        json={"assignee_id": assignee_user["id"], "title": "Not a participant yet"},
    )
    assert denied_assign.status_code == 422
    assert denied_assign.json()["error_code"] == "task_assignee_not_participant"

    # Add assignee_user to meeting participants as viewer
    assert (
        client.post(
            f"/api/v1/meetings/{meeting_id}/participants",
            headers=owner_headers,
            json={"user_id": assignee_user["id"], "access_level": "viewer"},
        ).status_code
        == 201
    )

    # Create two tasks with different priority scores
    low = client.post(
        f"/api/v1/meetings/{meeting_id}/tasks",
        headers=owner_headers,
        json={
            "assignee_id": assignee_user["id"],
            "title": "Update README",
            "priority_score": 0.35,
            "start_sec": 40.0,
            "end_sec": 55.0,
        },
    )
    assert low.status_code == 201
    low_id = low.json()["id"]

    high = client.post(
        f"/api/v1/meetings/{meeting_id}/tasks",
        headers=owner_headers,
        json={
            "assignee_id": assignee_user["id"],
            "title": "Fix SHA-256 verification",
            "source_quote": "Я виправлю перевірку SHA-256 до п'ятниці",
            "priority_score": 0.92,
            "semantic_importance": 0.9,
            "has_important_marker": True,
            "start_sec": 125.0,
            "end_sec": 135.0,
        },
    )
    assert high.status_code == 201
    high_id = high.json()["id"]
    assert high.json()["status"] == "pending_approval"
    assert high.json()["timecode"] == "[02:05]"

    # Meeting tasks ordered by priority_score DESC
    ordered = client.get(f"/api/v1/meetings/{meeting_id}/tasks", headers=owner_headers).json()
    assert [item["title"] for item in ordered] == ["Fix SHA-256 verification", "Update README"]

    # Meeting owner who is NOT the assignee cannot approve the task (MF-5)
    wrong_approver = client.post(
        f"/api/v1/tasks/{high_id}/approve", headers=owner_headers
    )
    assert wrong_approver.status_code == 403
    assert wrong_approver.json()["error_code"] == "task_approve_assignee_only"

    # Assignee approves the task
    approved = client.post(f"/api/v1/tasks/{high_id}/approve", headers=assignee_headers)
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"
    assert approved.json()["approved_at"] is not None

    # Double approval returns 409 Conflict
    second = client.post(f"/api/v1/tasks/{high_id}/approve", headers=assignee_headers)
    assert second.status_code == 409

    # Cannot mark pending_approval task as done before approval
    premature_done = client.post(f"/api/v1/tasks/{low_id}/complete", headers=assignee_headers)
    assert premature_done.status_code == 422
    assert premature_done.json()["error_code"] == "task_must_be_approved_first"

    # /tasks/my lists assignee's tasks before reassignment
    my_tasks = client.get("/api/v1/tasks/my", headers=assignee_headers).json()
    assert len(my_tasks) == 2

    # Approved task can be marked done via /complete
    completed = client.post(f"/api/v1/tasks/{high_id}/complete", headers=assignee_headers)
    assert completed.status_code == 200
    assert completed.json()["status"] == "done"

    # Reassigning a task requires meeting access and resets approval status
    other_user, other_token = register_and_login(client, email="qa@nure.ua", role="participant")
    other_headers = {"Authorization": f"Bearer {other_token}"}
    assert (
        client.patch(
            f"/api/v1/tasks/{high_id}",
            headers=owner_headers,
            json={"assignee_id": other_user["id"]},
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/v1/meetings/{meeting_id}/participants",
            headers=owner_headers,
            json={"user_id": other_user["id"], "access_level": "viewer"},
        ).status_code
        == 201
    )

    reassigned = client.patch(
        f"/api/v1/tasks/{high_id}",
        headers=owner_headers,
        json={"assignee_id": other_user["id"]},
    )
    assert reassigned.status_code == 200
    assert reassigned.json()["status"] == "pending_approval"
    assert reassigned.json()["approved_at"] is None
    assert len(client.get("/api/v1/tasks/my", headers=other_headers).json()) == 1

    # Revoking participant access blocks approval and hides tasks from /tasks/my
    assert (
        client.delete(
            f"/api/v1/meetings/{meeting_id}/participants/{other_user['id']}",
            headers=owner_headers,
        ).status_code
        == 204
    )
    assert client.post(f"/api/v1/tasks/{high_id}/approve", headers=other_headers).status_code == 403
    assert client.get("/api/v1/tasks/my", headers=other_headers).json() == []

    # Moment bookmark + whiteboard photo marker
    now = datetime(2026, 11, 26, 12, 10, 0, tzinfo=timezone.utc)
    moment = client.post(
        f"/api/v1/meetings/{meeting_id}/markers",
        headers=owner_headers,
        json={
            "event_time_utc": now.isoformat(),
            "offset_sec": 125.0,
            "label": "Ключове рішення по API",
        },
    )
    assert moment.status_code == 201
    assert moment.json()["timecode"] == "[02:05]"
    assert moment.json()["has_photo"] is False

    photo_bytes = b"\x89PNG\r\n\x1a\nFAKE_WHITEBOARD_IMAGE"
    photo_sha = hashlib.sha256(photo_bytes).hexdigest()
    photo = client.post(
        f"/api/v1/meetings/{meeting_id}/markers/photo",
        headers={**owner_headers, "X-Checksum-SHA256": photo_sha},
        data={
            "event_time_utc": now.isoformat(),
            "offset_sec": "180.0",
            "label": "ER-діаграма на дошці",
        },
        files={"file": ("board.png", photo_bytes, "image/png")},
    )
    assert photo.status_code == 201, photo.text
    photo_id = photo.json()["id"]
    assert photo.json()["has_photo"] is True
    assert photo.json()["timecode"] == "[03:00]"

    downloaded = client.get(
        f"/api/v1/meetings/{meeting_id}/markers/{photo_id}/photo",
        headers=owner_headers,
    )
    assert downloaded.status_code == 200
    assert downloaded.content == photo_bytes

    # Deleting marker deletes photo on disk too
    photo_dir = tmp_storage.base_dir / "photos" / meeting_id
    assert len(list(photo_dir.iterdir())) == 1
    assert (
        client.delete(
            f"/api/v1/meetings/{meeting_id}/markers/{photo_id}", headers=owner_headers
        ).status_code
        == 204
    )
    assert list(photo_dir.iterdir()) == []
