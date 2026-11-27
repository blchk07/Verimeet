import uuid

from fastapi import UploadFile
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import (
    AppError,
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from app.core.storage import LocalFileStorage
from app.models.meeting import AudioFile, Meeting, RecordingConsent


def upload_audio_file(
    db: Session,
    meeting: Meeting,
    upload_file: UploadFile,
    storage: LocalFileStorage,
    *,
    chunk_index: int = 0,
    duration_sec: float | None = None,
    sample_rate_hz: int | None = None,
    avg_rms_energy: float | None = None,
    expected_sha256: str | None = None,
) -> AudioFile:
    """Persist audio chunk after verifying explicit consent and SHA-256 checksum."""
    consent = db.scalar(
        select(RecordingConsent).where(RecordingConsent.meeting_id == meeting.id)
    )
    if consent is None or not consent.led_on:
        raise ForbiddenError("consent_required")

    existing_chunk = db.scalar(
        select(AudioFile).where(
            AudioFile.meeting_id == meeting.id,
            AudioFile.chunk_index == chunk_index,
        )
    )
    if existing_chunk is not None:
        raise ConflictError("audio_chunk_exists")

    normalized_expected = (
        expected_sha256.strip().lower()
        if expected_sha256 and expected_sha256.strip()
        else None
    )
    effective_expected_sha256 = normalized_expected
    if chunk_index == 0 and consent.first_chunk_sha256 is not None:
        consent_sha = consent.first_chunk_sha256.strip().lower()
        if normalized_expected is not None and normalized_expected != consent_sha:
            raise BadRequestError("checksum_mismatch")
        effective_expected_sha256 = consent_sha

    stored = storage.save_upload(
        f"audio/{meeting.id}",
        upload_file,
        expected_sha256=effective_expected_sha256,
        max_bytes=settings.max_audio_bytes,
    )

    audio = AudioFile(
        meeting_id=meeting.id,
        chunk_index=chunk_index,
        storage_key=stored.storage_key,
        original_filename=upload_file.filename or f"chunk_{chunk_index}.wav",
        mime_type=upload_file.content_type or "audio/wav",
        file_size_bytes=stored.size_bytes,
        sha256_checksum=stored.sha256,
        duration_sec=duration_sec,
        sample_rate_hz=sample_rate_hz,
        avg_rms_energy=avg_rms_energy,
    )
    try:
        db.add(audio)
        if chunk_index == 0 and consent.first_chunk_sha256 is None:
            consent.first_chunk_sha256 = stored.sha256
            db.add(consent)
        if meeting.status in ("created", "recording"):
            meeting.status = "uploaded"
            db.add(meeting)
        db.commit()
        db.refresh(audio)
        return audio
    except SQLAlchemyError as exc:
        db.rollback()
        storage.delete_file(stored.storage_key)
        raise AppError("db_error", status_code=500) from exc


def list_audio_files(db: Session, meeting_id: uuid.UUID) -> list[AudioFile]:
    """List uploaded audio chunks for a meeting ordered by chunk_index."""
    stmt = (
        select(AudioFile)
        .where(AudioFile.meeting_id == meeting_id)
        .order_by(AudioFile.chunk_index.asc())
    )
    return list(db.scalars(stmt))


def get_audio_file(db: Session, meeting_id: uuid.UUID, audio_id: uuid.UUID) -> AudioFile:
    """Fetch a specific audio file belonging to the given meeting."""
    audio = db.scalar(
        select(AudioFile).where(
            AudioFile.id == audio_id,
            AudioFile.meeting_id == meeting_id,
        )
    )
    if audio is None:
        raise NotFoundError("not_found")
    return audio
