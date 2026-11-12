import uuid
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, String, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, utcnow


class User(Base):
    """Registered platform user with role and localization preferences."""

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('admin', 'organizer', 'participant')", name="ck_users_role"),
        CheckConstraint("locale IN ('uk', 'en')", name="ck_users_locale"),
        CheckConstraint("unit_system IN ('metric', 'imperial')", name="ck_users_unit_system"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str] = mapped_column(String(150), nullable=False)
    role: Mapped[str] = mapped_column(
        String(20), nullable=False, default="participant", server_default="participant"
    )
    locale: Mapped[str] = mapped_column(
        String(10), nullable=False, default="uk", server_default="uk"
    )
    timezone: Mapped[str] = mapped_column(
        String(64), nullable=False, default="Europe/Kyiv", server_default="Europe/Kyiv"
    )
    unit_system: Mapped[str] = mapped_column(
        String(16), nullable=False, default="metric", server_default="metric"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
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

    devices: Mapped[list["IoTDevice"]] = relationship(
        back_populates="owner", cascade="all, delete-orphan"
    )
    owned_meetings: Mapped[list["Meeting"]] = relationship(back_populates="owner")
    participations: Mapped[list["MeetingParticipant"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
