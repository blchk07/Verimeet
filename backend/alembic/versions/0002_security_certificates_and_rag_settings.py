"""Add security_certificates table and default rag_config setting.

Revision ID: 0002_security_certificates
Revises: 0001_initial_schema
Create Date: 2026-12-03 19:20:00+02:00
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "0002_security_certificates"
down_revision: str | Sequence[str] | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "security_certificates",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("device_id", sa.Uuid(), nullable=True),
        sa.Column("cert_type", sa.String(length=24), nullable=False),
        sa.Column("common_name", sa.String(length=255), nullable=False),
        sa.Column("serial_number", sa.String(length=64), nullable=False),
        sa.Column("fingerprint_sha256", sa.String(length=64), nullable=False),
        sa.Column("cert_storage_key", sa.String(length=512), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revocation_reason", sa.String(length=255), nullable=True),
        sa.Column("created_by_id", sa.Uuid(), nullable=True),
        sa.CheckConstraint(
            "cert_type IN ('ca', 'server', 'iot_client')",
            name="ck_security_certificates_type",
        ),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["device_id"], ["iot_devices.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("fingerprint_sha256"),
        sa.UniqueConstraint("serial_number"),
    )
    op.create_index(
        "ix_security_certificates_cert_type",
        "security_certificates",
        ["cert_type"],
        unique=False,
    )
    op.create_index(
        "ix_security_certificates_device_id",
        "security_certificates",
        ["device_id"],
        unique=False,
    )

    op.execute(
        sa.text(
            """
            INSERT INTO system_settings (key, value, description)
            VALUES (
                'rag_config',
                '{"top_k": 5, "min_similarity": 0.15, "marker_proximity_sec": 15.0, "llm_temperature": 0.15}'::jsonb,
                'RAG retrieval top-k, cosine threshold, marker proximity window, and LLM temperature'
            )
            ON CONFLICT (key) DO NOTHING
            """
        )
    )


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM system_settings WHERE key = 'rag_config'"))
    op.drop_index("ix_security_certificates_device_id", table_name="security_certificates")
    op.drop_index("ix_security_certificates_cert_type", table_name="security_certificates")
    op.drop_table("security_certificates")
