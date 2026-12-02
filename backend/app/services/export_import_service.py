from __future__ import annotations

import csv
import io
import json
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import BadRequestError
from app.core.i18n import (
    EXPORT_LABELS,
    format_datetime_local,
    format_timecode,
    format_timecode_range,
)
from app.models.device import IoTDevice
from app.models.knowledge import MeetingMarker, SummaryItem, Task, TranscriptSegment
from app.models.meeting import Meeting, RecordingConsent, RecordingPause
from app.models.system import AuditLog
from app.models.user import User
from app.services import analytics_service, meeting_service


def export_meeting(
    db: Session,
    meeting: Meeting,
    user: User,
    fmt: Literal["json", "csv", "markdown"] = "json",
    *,
    locale_override: str | None = None,
) -> tuple[bytes, str, str]:
    """Export complete meeting protocol in JSON, UTF-8 CSV, or localized Markdown."""
    eff_locale = locale_override or user.locale
    if eff_locale not in EXPORT_LABELS:
        eff_locale = "uk"
    labels = EXPORT_LABELS[eff_locale]

    consent = db.scalar(
        select(RecordingConsent).where(RecordingConsent.meeting_id == meeting.id)
    )
    pauses = list(
        db.scalars(
            select(RecordingPause)
            .where(RecordingPause.meeting_id == meeting.id)
            .order_by(RecordingPause.paused_at.asc())
        )
    )
    segments = list(
        db.scalars(
            select(TranscriptSegment)
            .where(TranscriptSegment.meeting_id == meeting.id)
            .order_by(TranscriptSegment.segment_index.asc(), TranscriptSegment.start_sec.asc())
        )
    )
    summaries = list(
        db.scalars(
            select(SummaryItem)
            .where(SummaryItem.meeting_id == meeting.id)
            .order_by(SummaryItem.start_sec.asc())
        )
    )
    tasks = list(
        db.scalars(
            select(Task)
            .where(Task.meeting_id == meeting.id)
            .order_by(Task.priority_score.desc().nulls_last(), Task.created_at.asc())
        )
    )
    markers = list(
        db.scalars(
            select(MeetingMarker)
            .where(MeetingMarker.meeting_id == meeting.id)
            .order_by(MeetingMarker.offset_sec.asc())
        )
    )
    analytics = analytics_service.get_meeting_analytics(
        db, meeting, user, locale_override=eff_locale
    )

    if fmt == "json":
        payload = {
            "meeting": {
                "id": str(meeting.id),
                "title": meeting.title,
                "description": meeting.description,
                "language": meeting.language,
                "status": meeting.status,
                "started_at_utc": meeting.started_at.isoformat() if meeting.started_at else None,
                "started_at_local": format_datetime_local(
                    meeting.started_at, user.timezone, eff_locale
                ),
                "ended_at_utc": meeting.ended_at.isoformat() if meeting.ended_at else None,
            },
            "consent": {
                "recorded": consent is not None,
                "led_on": consent.led_on if consent else False,
                "consent_method": consent.consent_method if consent else None,
                "consented_at_utc": consent.consented_at.isoformat() if consent else None,
                "participants": consent.participants if consent else [],
                "first_chunk_sha256": consent.first_chunk_sha256 if consent else None,
            },
            "pauses": [
                {
                    "paused_at": p.paused_at.isoformat(),
                    "resumed_at": p.resumed_at.isoformat(),
                    "duration_sec": round((p.resumed_at - p.paused_at).total_seconds(), 2),
                }
                for p in pauses
            ],
            "summary": [
                {
                    "section_type": s.section_type,
                    "timecode": format_timecode_range(s.start_sec, s.end_sec),
                    "start_sec": s.start_sec,
                    "end_sec": s.end_sec,
                    "content": s.content,
                    "model_name": s.model_name,
                }
                for s in summaries
            ],
            "tasks": [
                {
                    "id": str(t.id),
                    "title": t.title,
                    "status": t.status,
                    "priority_score": t.priority_score,
                    "semantic_importance": t.semantic_importance,
                    "has_important_marker": t.has_important_marker,
                    "due_date": t.due_date.isoformat() if t.due_date else None,
                    "timecode": format_timecode(t.start_sec) if t.start_sec is not None else None,
                    "source_quote": t.source_quote,
                }
                for t in tasks
            ],
            "markers": [
                {
                    "id": str(m.id),
                    "marker_type": m.marker_type,
                    "offset_sec": m.offset_sec,
                    "timecode": format_timecode(m.offset_sec),
                    "label": m.label,
                    "has_photo": m.photo_storage_key is not None,
                    "photo_sha256": m.photo_sha256,
                }
                for m in markers
            ],
            "transcript": [
                {
                    "segment_index": seg.segment_index,
                    "speaker_label": seg.speaker_label,
                    "start_sec": seg.start_sec,
                    "end_sec": seg.end_sec,
                    "timecode": format_timecode(seg.start_sec),
                    "text": seg.text,
                    "confidence": seg.confidence,
                    "is_edited": seg.is_edited,
                }
                for seg in segments
            ],
            "analytics": analytics.model_dump(mode="json"),
        }
        data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        return data, "application/json; charset=utf-8", f"meeting_{meeting.id}.json"

    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "record_type",
                "timecode",
                "speaker_or_section",
                "status_or_confidence",
                "priority_score",
                "content",
            ]
        )
        for s in summaries:
            writer.writerow(
                [
                    "summary",
                    format_timecode_range(s.start_sec, s.end_sec),
                    s.section_type,
                    s.model_name or "",
                    "",
                    s.content,
                ]
            )
        for t in tasks:
            writer.writerow(
                [
                    "task",
                    format_timecode(t.start_sec) if t.start_sec is not None else "",
                    t.title,
                    t.status,
                    t.priority_score if t.priority_score is not None else "",
                    t.source_quote or t.description or "",
                ]
            )
        for seg in segments:
            writer.writerow(
                [
                    "transcript",
                    format_timecode(seg.start_sec),
                    seg.speaker_label or "",
                    seg.confidence if seg.confidence is not None else "",
                    "",
                    seg.text,
                ]
            )
        data = ("\ufeff" + buf.getvalue()).encode("utf-8")
        return data, "text/csv; charset=utf-8", f"meeting_{meeting.id}.csv"

    if fmt == "markdown":
        lines: list[str] = [
            f"# {labels['protocol_title']}: {meeting.title}",
            "",
            f"- **{labels['language']}:** {meeting.language}",
            f"- **{labels['status']}:** {meeting.status}",
            f"- **{labels['started_at']}:** {analytics.localized.started_at_local or '-'}",
            f"- **{labels['consent']}:** {labels['consent_verified'] if (consent and consent.led_on) else labels['consent_missing']}",
            "",
            f"## {labels['analytics']}",
            f"- **{labels['duration']}:** {analytics.total_duration_sec:.1f} s",
            f"- **{labels['active_speech']}:** {analytics.active_speech_sec:.1f} s ({analytics.speech_ratio * 100:.1f}%)",
            f"- **{labels['wpm']}:** {analytics.words_per_minute:.1f}",
            f"- **{labels['mic_range']}:** {analytics.localized.recommended_mic_range}",
            "",
            f"## {labels['summary']}",
        ]
        for sec in ("decision", "key_point", "open_question"):
            sec_items = [s for s in summaries if s.section_type == sec]
            if not sec_items:
                continue
            lines.append(f"### {labels[sec]}")
            for s in sec_items:
                lines.append(f"- {format_timecode_range(s.start_sec, s.end_sec)} {s.content}")

        lines.extend(["", f"## {labels['tasks']}"])
        if tasks:
            for t in tasks:
                tc = format_timecode(t.start_sec) if t.start_sec is not None else "[-]"
                status_lbl = labels.get(f"task_status_{t.status}", t.status)
                score_str = f"S={t.priority_score:.2f}" if t.priority_score is not None else "S=-"
                lines.append(f"- [{status_lbl}] ({score_str}) {tc} **{t.title}**")
        else:
            lines.append("-")

        lines.extend(["", f"## {labels['markers']}"])
        for m in markers:
            photo_tag = " [photo]" if m.photo_storage_key else ""
            lines.append(f"- {format_timecode(m.offset_sec)} `{m.marker_type}`{photo_tag}: {m.label or '-'}")

        lines.extend(["", f"## {labels['transcript']}"])
        for seg in segments:
            spk = f"**{seg.speaker_label}**: " if seg.speaker_label else ""
            lines.append(f"- {format_timecode(seg.start_sec)} {spk}{seg.text}")

        data = "\n".join(lines).encode("utf-8")
        return data, "text/markdown; charset=utf-8", f"meeting_{meeting.id}.md"

    raise BadRequestError("unsupported_export_format")


def export_user_gdpr_data(db: Session, user: User) -> dict:
    """Export personal user profile, devices, accessible meetings, tasks, and audit log (GDPR)."""
    devices = list(
        db.scalars(select(IoTDevice).where(IoTDevice.owner_id == user.id))
    )
    meetings = meeting_service.list_accessible_meetings(db, user, limit=1000, offset=0)
    assigned_tasks = list(
        db.scalars(select(Task).where(Task.assignee_id == user.id))
    )
    audits = list(
        db.scalars(
            select(AuditLog)
            .where(AuditLog.user_id == user.id)
            .order_by(AuditLog.created_at.desc())
            .limit(500)
        )
    )

    return {
        "user": {
            "id": str(user.id),
            "email": user.email,
            "full_name": user.full_name,
            "role": user.role,
            "locale": user.locale,
            "timezone": user.timezone,
            "unit_system": user.unit_system,
            "is_active": user.is_active,
            "created_at": user.created_at.isoformat(),
        },
        "iot_devices": [
            {
                "id": str(d.id),
                "name": d.name,
                "hardware_id": d.hardware_id,
                "firmware_version": d.firmware_version,
                "storage_free_mb": d.storage_free_mb,
                "is_active": d.is_active,
            }
            for d in devices
        ],
        "meetings": [
            {
                "id": str(m.id),
                "title": m.title,
                "language": m.language,
                "status": m.status,
                "is_owner": m.owner_id == user.id,
                "created_at": m.created_at.isoformat(),
            }
            for m in meetings
        ],
        "assigned_tasks": [
            {
                "id": str(t.id),
                "meeting_id": str(t.meeting_id),
                "title": t.title,
                "status": t.status,
                "priority_score": t.priority_score,
                "approved_at": t.approved_at.isoformat() if t.approved_at else None,
            }
            for t in assigned_tasks
        ],
        "audit_trail": [
            {
                "id": str(a.id),
                "action": a.action,
                "entity_type": a.entity_type,
                "entity_id": str(a.entity_id) if a.entity_id else None,
                "created_at": a.created_at.isoformat(),
            }
            for a in audits
        ],
    }
