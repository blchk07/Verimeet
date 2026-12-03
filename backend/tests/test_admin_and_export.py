from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tests.conftest import create_admin_and_login, register_and_login


def test_admin_rbac_users_uk_sort_and_settings_recalculation(
    client: TestClient, db_session: Session
) -> None:
    _, org_token = register_and_login(
        client, email="org@nure.ua", full_name="Ґанок Андрій", role="organizer"
    )
    _, part_token = register_and_login(
        client, email="part@nure.ua", full_name="Іван Коваль", role="participant"
    )
    admin_user, admin_token = create_admin_and_login(
        client, db_session, email="root@nure.ua", full_name="Євген Адмін"
    )
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    org_headers = {"Authorization": f"Bearer {org_token}"}

    # Non-admin users are strictly blocked from /admin/*
    assert (
        client.get("/api/v1/admin/users", headers={"Authorization": f"Bearer {part_token}"}).status_code
        == 403
    )
    assert client.get("/api/v1/admin/settings", headers=org_headers).status_code == 403

    # Ukrainian alphabetical collation: Ґ < Є < І
    listed = client.get(
        "/api/v1/admin/users",
        headers={**admin_headers, "Accept-Language": "uk"},
        params={"sort_by": "name_asc"},
    )
    assert listed.status_code == 200
    names = [u["full_name"] for u in listed.json()]
    assert names == ["Ґанок Андрій", "Євген Адмін", "Іван Коваль"]

    # Last active admin cannot be demoted or deactivated
    demote_last = client.patch(
        f"/api/v1/admin/users/{admin_user['id']}",
        headers=admin_headers,
        json={"role": "organizer"},
    )
    assert demote_last.status_code == 409
    assert demote_last.json()["error_code"] == "admin_cannot_demote_last"

    # Create meeting & task without explicit priority_score -> Formula (2.2) auto-computes S
    meeting = client.post(
        "/api/v1/meetings", headers=org_headers, json={"title": "Планування релізу"}
    ).json()
    due_soon = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    task = client.post(
        f"/api/v1/meetings/{meeting['id']}/tasks",
        headers=org_headers,
        json={
            "title": "Перевірити бекапи",
            "semantic_importance": 0.9,
            "due_date": due_soon,
            "has_important_marker": True,
        },
    ).json()
    old_score = task["priority_score"]
    assert old_score is not None and old_score > 0.7

    # Invalid weights (sum != 1) rejected with 422
    bad_weights = client.put(
        "/api/v1/admin/settings/priority_weights",
        headers=admin_headers,
        json={"value": {"w1": 0.5, "w2": 0.5, "w3": 0.5}},
    )
    assert bad_weights.status_code == 422

    # Valid weight update recalculates all tasks automatically
    upd_weights = client.put(
        "/api/v1/admin/settings/priority_weights",
        headers=admin_headers,
        json={"value": {"w1": 0.1, "w2": 0.1, "w3": 0.8}},
    )
    assert upd_weights.status_code == 200
    assert upd_weights.json()["recalculated_tasks"] == 1

    updated_tasks = client.get(
        f"/api/v1/meetings/{meeting['id']}/tasks", headers=org_headers
    ).json()
    assert updated_tasks[0]["priority_score"] != old_score
    assert updated_tasks[0]["priority_score"] > 0.9


def test_export_import_backup_restore_and_system_stats(
    client: TestClient, db_session: Session, tmp_storage
) -> None:
    _, admin_token = create_admin_and_login(client, db_session, email="sysadmin@nure.ua")
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    # Register IoT device and send low-storage heartbeat (< 500 MB)
    dev = client.post(
        "/api/v1/devices",
        headers=admin_headers,
        json={"name": "RPi Low SD", "hardware_id": "rpi-zero2w-lowsd"},
    ).json()
    client.post(
        "/api/v1/device/heartbeat",
        headers={"X-Device-Token": dev["device_token"]},
        json={"storage_free_mb": 240, "is_recording": False},
    )

    # Import a meeting via /admin/import
    imp = client.post(
        "/api/v1/admin/import",
        headers=admin_headers,
        json={
            "meetings": [
                {
                    "title": "Імпортована нарада",
                    "language": "uk",
                    "transcript": [
                        {
                            "segment_index": 0,
                            "speaker_label": "Марія",
                            "start_sec": 5.0,
                            "end_sec": 12.0,
                            "text": "Потрібно підготувати звіт до третьої лабораторної.",
                        }
                    ],
                    "summary": [
                        {
                            "section_type": "decision",
                            "content": "Затверджено план третьої лабораторної.",
                            "start_sec": 5.0,
                            "end_sec": 12.0,
                        }
                    ],
                    "tasks": [
                        {
                            "title": "Підготувати звіт",
                            "semantic_importance": 0.85,
                            "has_important_marker": True,
                        }
                    ],
                }
            ]
        },
    )
    assert imp.status_code == 200, imp.text
    assert imp.json()["meetings_imported"] == 1
    assert imp.json()["tasks_imported"] == 1

    meetings = client.get("/api/v1/meetings", headers=admin_headers).json()
    meeting_id = meetings[0]["id"]

    # Export meeting in JSON, CSV, and Markdown (uk and en)
    for fmt in ("json", "csv", "markdown"):
        exp = client.get(
            f"/api/v1/meetings/{meeting_id}/export",
            headers={**admin_headers, "Accept-Language": "uk"},
            params={"format": fmt},
        )
        assert exp.status_code == 200
        assert len(exp.content) > 50

    md_en = client.get(
        f"/api/v1/meetings/{meeting_id}/export",
        headers={**admin_headers, "Accept-Language": "en"},
        params={"format": "markdown"},
    )
    assert "Meeting Protocol" in md_en.text

    # GDPR personal data export must not leak password_hash or token_hash
    gdpr = client.get("/api/v1/users/me/export", headers=admin_headers)
    assert gdpr.status_code == 200
    assert "password_hash" not in gdpr.text
    assert "token_hash" not in gdpr.text

    # Create ZIP backup
    bkp = client.post("/api/v1/admin/backups", headers=admin_headers)
    assert bkp.status_code == 201, bkp.text
    backup_id = bkp.json()["backup_id"]

    dl = client.get(f"/api/v1/admin/backups/{backup_id}/download", headers=admin_headers)
    assert dl.status_code == 200
    assert dl.content[:2] == b"PK"

    # Change setting, then restore settings scope from backup
    client.put(
        "/api/v1/admin/settings/priority_weights",
        headers=admin_headers,
        json={"value": {"w1": 0.7, "w2": 0.2, "w3": 0.1}},
    )
    restored = client.post(
        f"/api/v1/admin/backups/{backup_id}/restore",
        headers=admin_headers,
        json={"scope": "settings"},
    )
    assert restored.status_code == 200
    assert restored.json()["scope"] == "settings"

    settings_after = {
        s["key"]: s["value"]
        for s in client.get("/api/v1/admin/settings", headers=admin_headers).json()
    }
    assert settings_after["priority_weights"] == {"w1": 0.4, "w2": 0.4, "w3": 0.2}

    # Tampered backup ZIP must be rejected by SHA-256 verification
    zip_path: Path = tmp_storage.resolve_path(f"backups/{backup_id}.zip")
    zip_path.write_bytes(b"corrupted-zip-data")
    tampered = client.post(
        f"/api/v1/admin/backups/{backup_id}/restore",
        headers=admin_headers,
        json={"scope": "settings"},
    )
    assert tampered.status_code == 400
    assert tampered.json()["error_code"] == "backup_corrupted"

    # System stats reports MicroSD low-storage warning and audit logs work
    stats = client.get("/api/v1/admin/system/stats", headers=admin_headers).json()
    assert len(stats["low_storage_devices"]) == 1
    assert stats["low_storage_devices"][0]["hardware_id"] == "rpi-zero2w-lowsd"

    logs = client.get("/api/v1/admin/audit-logs", headers=admin_headers).json()
    assert len(logs) >= 3
    assert logs[0]["created_at_local"] is not None
