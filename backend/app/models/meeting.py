import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, utcnow


class Meeting(Base):
    """Recorded meeting session that aggregates audio, transcript, and knowledge."""

    __tablename__ = "meetings"
    __table_args__ = (
        UniqueConstraint("device_id", "local_session_id", name="uq_meetings_device_local_session"),
        CheckConstraint("language IN ('uk', 'en')", name="ck_meetings_language"),
        CheckConstraint(
            "status IN ('created', 'recording', 'uploaded', 'transcribing', 'processed', 'failed')",
            name="ck_meetings_status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("iot_devices.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    local_session_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    language: Mapped[str] = mapped_column(
        String(10), nullable=False, default="uk", server_default="uk"
    )
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="created", server_default="created"
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
    )

    owner: Mapped["User"] = relationship(back_populates="owned_meetings")
    device: Mapped["IoTDevice | None"] = relationship(back_populates="meetings")
    participants: Mapped[list["MeetingParticipant"]] = relationship(
        back_populates="meeting", cascade="all, delete-orphan"
    )
    consent: Mapped["RecordingConsent | None"] = relationship(
        back_populates="meeting", cascade="all, delete-orphan", uselist=False
    )
    pauses: Mapped[list["RecordingPause"]] = relationship(
        back_populates="meeting", cascade="all, delete-orphan"
    )
    audio_files: Mapped[list["AudioFile"]] = relationship(
        back_populates="meeting", cascade="all, delete-orphan"
    )
    transcript_segments: Mapped[list["TranscriptSegment"]] = relationship(
        back_populates="meeting", cascade="all, delete-orphan"
    )
    summary_items: Mapped[list["SummaryItem"]] = relationship(
        back_populates="meeting", cascade="all, delete-orphan"
    )
    tasks: Mapped[list["Task"]] = relationship(
        back_populates="meeting", cascade="all, delete-orphan"
    )
    markers: Mapped[list["MeetingMarker"]] = relationship(
        back_populates="meeting", cascade="all, delete-orphan"
    )


class MeetingParticipant(Base):
    """Per-meeting access grant distinguishing private and shared meetings."""

    __tablename__ = "meeting_participants"
    __table_args__ = (
        UniqueConstraint("meeting_id", "user_id", name="uq_meeting_participants_meeting_user"),
        CheckConstraint(
            "access_level IN ('editor', 'viewer')", name="ck_meeting_participants_access"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    meeting_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("meetings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    access_level: Mapped[str] = mapped_column(
        String(16), nullable=False, default="viewer", server_default="viewer"
    )
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )

    meeting: Mapped["Meeting"] = relationship(back_populates="participants")
    user: Mapped["User"] = relationship(back_populates="participations")


class RecordingConsent(Base):
    """Mandatory explicit recording consent with visible LED verification (GDPR / MF-1)."""

    __tablename__ = "recording_consents"
    __table_args__ = (
        CheckConstraint(
            "consent_method IN ('gpio_button', 'android_app', 'web_confirm')",
            name="ck_recording_consents_method",
        ),
        CheckConstraint("led_on = true", name="ck_recording_consents_led_on"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    meeting_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("meetings.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("iot_devices.id", ondelete="SET NULL"), nullable=True
    )
    confirmed_by_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    consent_method: Mapped[str] = mapped_column(String(24), nullable=False)
    led_on: Mapped[bool] = mapped_column(Boolean, nullable=False)
    participants: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    first_chunk_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    consented_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )

    meeting: Mapped["Meeting"] = relationship(back_populates="consent")


class RecordingPause(Base):
    """Pause interval recorded by Raspberry Pi Zero 2 W for timeline offset correction."""

    __tablename__ = "recording_pauses"
    __table_args__ = (
        CheckConstraint("resumed_at > paused_at", name="ck_recording_pauses_interval"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    meeting_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("meetings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    paused_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    resumed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    meeting: Mapped["Meeting"] = relationship(back_populates="pauses")


class AudioFile(Base):
    """Uploaded audio file or chunk stored on disk with SHA-256 integrity checksum."""

    __tablename__ = "audio_files"
    __table_args__ = (
        UniqueConstraint("meeting_id", "chunk_index", name="uq_audio_files_meeting_chunk"),
        CheckConstraint("chunk_index >= 0", name="ck_audio_files_chunk_index"),
        CheckConstraint("file_size_bytes >= 0", name="ck_audio_files_size"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    meeting_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("meetings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    chunk_index: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    storage_key: Mapped[str] = mapped_column(String(512), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(
        String(64), nullable=False, default="audio/wav", server_default="audio/wav"
    )
    file_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    duration_sec: Mapped[float | None] = mapped_column(Float, nullable=True)
    sample_rate_hz: Mapped[int | None] = mapped_column(Integer, nullable=True)
    avg_rms_energy: Mapped[float | None] = mapped_column(Float, nullable=True)
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )

    meeting: Mapped["Meeting"] = relationship(back_populates="audio_files")
