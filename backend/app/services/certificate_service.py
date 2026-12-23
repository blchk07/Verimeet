from __future__ import annotations

import ipaddress
import uuid
from datetime import datetime, timedelta, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.exceptions import AppError, ConflictError, NotFoundError, UnprocessableError
from app.core.storage import LocalFileStorage
from app.db.base import utcnow
from app.models.certificate import SecurityCertificate
from app.models.device import IoTDevice
from app.models.system import AuditLog
from app.models.user import User
from app.schemas.admin import (
    CertificateIssuedResponse,
    CertificateResponse,
)

EXPIRING_SOON_DAYS = 30


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _compute_status(cert: SecurityCertificate, now: datetime) -> tuple[str, int]:
    expires = _ensure_utc(cert.expires_at)
    days_left = max(0, int((expires - now).total_seconds() // 86400))
    if cert.revoked_at is not None:
        return "revoked", days_left
    if expires <= now:
        return "expired", 0
    if days_left <= EXPIRING_SOON_DAYS:
        return "expiring_soon", days_left
    return "valid", days_left


def to_certificate_response(cert: SecurityCertificate) -> CertificateResponse:
    now = utcnow()
    status_val, days_left = _compute_status(cert, now)
    return CertificateResponse(
        id=cert.id,
        device_id=cert.device_id,
        cert_type=cert.cert_type,
        common_name=cert.common_name,
        serial_number=cert.serial_number,
        fingerprint_sha256=cert.fingerprint_sha256,
        issued_at=cert.issued_at,
        expires_at=cert.expires_at,
        revoked_at=cert.revoked_at,
        revocation_reason=cert.revocation_reason,
        status=status_val,
        days_remaining=days_left,
    )


def _generate_rsa_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _private_key_pem(key: rsa.RSAPrivateKey) -> bytes:
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )


def _cert_pem(cert: x509.Certificate) -> bytes:
    return cert.public_bytes(serialization.Encoding.PEM)


def _get_active_ca(db: Session) -> SecurityCertificate | None:
    now = utcnow()
    return db.scalar(
        select(SecurityCertificate)
        .where(
            SecurityCertificate.cert_type == "ca",
            SecurityCertificate.revoked_at.is_(None),
            SecurityCertificate.expires_at > now,
        )
        .order_by(SecurityCertificate.issued_at.desc())
    )


def _load_ca_material(
    db: Session, storage: LocalFileStorage
) -> tuple[SecurityCertificate, x509.Certificate, rsa.RSAPrivateKey]:
    ca_row = _get_active_ca(db)
    if ca_row is None:
        raise UnprocessableError("ca_not_initialized")

    ca_cert_bytes = storage.read_bytes(ca_row.cert_storage_key)
    ca_key_bytes = storage.read_bytes(f"certs/ca_private_{ca_row.serial_number}.key")
    ca_cert = x509.load_pem_x509_certificate(ca_cert_bytes)
    ca_key = serialization.load_pem_private_key(ca_key_bytes, password=None)
    if not isinstance(ca_key, rsa.RSAPrivateKey):
        raise AppError("storage_error", status_code=500)
    return ca_row, ca_cert, ca_key


def init_or_get_ca(
    db: Session,
    storage: LocalFileStorage,
    actor_user: User,
    *,
    common_name: str = "VeriMeet Root CA",
    valid_days: int = 1825,
) -> tuple[CertificateResponse, bool]:
    """Initialize internal VeriMeet Root CA or return existing active CA."""
    existing = _get_active_ca(db)
    if existing is not None:
        return to_certificate_response(existing), False

    ca_key = _generate_rsa_key()
    now = utcnow()
    expires = now + timedelta(days=valid_days)
    serial = x509.random_serial_number()
    serial_hex = format(serial, "x")

    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "VeriMeet"),
            x509.NameAttribute(NameOID.COMMON_NAME, common_name.strip()),
        ]
    )
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(ca_key.public_key())
        .serial_number(serial)
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(expires)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )

    cert_bytes = _cert_pem(cert)
    key_bytes = _private_key_pem(ca_key)
    fingerprint = cert.fingerprint(hashes.SHA256()).hex()

    stored_cert = storage.save_bytes("certs", f"ca_{serial_hex}.pem", cert_bytes)
    storage.save_bytes("certs", f"ca_private_{serial_hex}.key", key_bytes)

    row = SecurityCertificate(
        cert_type="ca",
        common_name=common_name.strip(),
        serial_number=serial_hex,
        fingerprint_sha256=fingerprint,
        cert_storage_key=stored_cert.storage_key,
        issued_at=now,
        expires_at=expires,
        created_by_id=actor_user.id,
    )
    try:
        db.add(row)
        db.flush()
        db.add(
            AuditLog(
                user_id=actor_user.id,
                action="cert.ca_init",
                entity_type="security_certificate",
                entity_id=row.id,
                details={"common_name": row.common_name, "serial_number": serial_hex},
            )
        )
        db.commit()
        db.refresh(row)
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc

    return to_certificate_response(row), True


def issue_server_certificate(
    db: Session,
    storage: LocalFileStorage,
    actor_user: User,
    *,
    common_name: str = "localhost",
    san_dns: list[str] | None = None,
    san_ips: list[str] | None = None,
    valid_days: int = 365,
) -> CertificateIssuedResponse:
    """Issue an HTTPS server TLS certificate signed by VeriMeet Root CA."""
    ca_row, ca_cert, ca_key = _load_ca_material(db, storage)
    ca_pem = storage.read_bytes(ca_row.cert_storage_key).decode("utf-8")

    leaf_key = _generate_rsa_key()
    now = utcnow()
    expires = now + timedelta(days=valid_days)
    serial = x509.random_serial_number()
    serial_hex = format(serial, "x")

    dns_entries = san_dns if san_dns is not None else [common_name.strip(), "localhost"]
    ip_entries = san_ips if san_ips is not None else ["127.0.0.1"]
    san_names: list[x509.GeneralName] = [
        x509.DNSName(name.strip()) for name in dns_entries if name.strip()
    ]
    for ip_str in ip_entries:
        if ip_str.strip():
            san_names.append(x509.IPAddress(ipaddress.ip_address(ip_str.strip())))

    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "VeriMeet"),
            x509.NameAttribute(NameOID.COMMON_NAME, common_name.strip()),
        ]
    )
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(ca_cert.subject)
        .public_key(leaf_key.public_key())
        .serial_number(serial)
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(expires)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
    )
    if san_names:
        builder = builder.add_extension(x509.SubjectAlternativeName(san_names), critical=False)

    cert = builder.sign(ca_key, hashes.SHA256())
    cert_bytes = _cert_pem(cert)
    key_bytes = _private_key_pem(leaf_key)
    fingerprint = cert.fingerprint(hashes.SHA256()).hex()

    # Persist ONLY the public certificate; return private key once to the administrator
    stored_cert = storage.save_bytes("certs", f"server_{serial_hex}.pem", cert_bytes)

    row = SecurityCertificate(
        cert_type="server",
        common_name=common_name.strip(),
        serial_number=serial_hex,
        fingerprint_sha256=fingerprint,
        cert_storage_key=stored_cert.storage_key,
        issued_at=now,
        expires_at=expires,
        created_by_id=actor_user.id,
    )
    try:
        db.add(row)
        db.flush()
        db.add(
            AuditLog(
                user_id=actor_user.id,
                action="cert.issue",
                entity_type="security_certificate",
                entity_id=row.id,
                details={"cert_type": "server", "common_name": row.common_name},
            )
        )
        db.commit()
        db.refresh(row)
    except SQLAlchemyError as exc:
        db.rollback()
        storage.delete_file(stored_cert.storage_key)
        raise AppError("db_error", status_code=500) from exc

    return CertificateIssuedResponse(
        certificate=to_certificate_response(row),
        certificate_pem=cert_bytes.decode("utf-8"),
        private_key_pem=key_bytes.decode("utf-8"),
        ca_certificate_pem=ca_pem,
    )


def issue_device_certificate(
    db: Session,
    storage: LocalFileStorage,
    actor_user: User,
    device_id: uuid.UUID,
    *,
    valid_days: int = 365,
) -> CertificateIssuedResponse:
    """Issue a client mTLS X.509 certificate bound to a Raspberry Pi Zero 2 W hardware_id."""
    device = db.get(IoTDevice, device_id)
    if device is None:
        raise NotFoundError("not_found")

    ca_row, ca_cert, ca_key = _load_ca_material(db, storage)
    ca_pem = storage.read_bytes(ca_row.cert_storage_key).decode("utf-8")

    leaf_key = _generate_rsa_key()
    now = utcnow()
    expires = now + timedelta(days=valid_days)
    serial = x509.random_serial_number()
    serial_hex = format(serial, "x")

    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "VeriMeet IoT"),
            x509.NameAttribute(NameOID.COMMON_NAME, device.hardware_id),
        ]
    )
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(ca_cert.subject)
        .public_key(leaf_key.public_key())
        .serial_number(serial)
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(expires)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )

    cert_bytes = _cert_pem(cert)
    key_bytes = _private_key_pem(leaf_key)
    fingerprint = cert.fingerprint(hashes.SHA256()).hex()

    stored_cert = storage.save_bytes("certs", f"iot_{serial_hex}.pem", cert_bytes)

    row = SecurityCertificate(
        device_id=device.id,
        cert_type="iot_client",
        common_name=device.hardware_id,
        serial_number=serial_hex,
        fingerprint_sha256=fingerprint,
        cert_storage_key=stored_cert.storage_key,
        issued_at=now,
        expires_at=expires,
        created_by_id=actor_user.id,
    )
    try:
        db.add(row)
        db.flush()
        db.add(
            AuditLog(
                user_id=actor_user.id,
                device_id=device.id,
                action="cert.issue",
                entity_type="security_certificate",
                entity_id=row.id,
                details={
                    "cert_type": "iot_client",
                    "hardware_id": device.hardware_id,
                },
            )
        )
        db.commit()
        db.refresh(row)
    except SQLAlchemyError as exc:
        db.rollback()
        storage.delete_file(stored_cert.storage_key)
        raise AppError("db_error", status_code=500) from exc

    return CertificateIssuedResponse(
        certificate=to_certificate_response(row),
        certificate_pem=cert_bytes.decode("utf-8"),
        private_key_pem=key_bytes.decode("utf-8"),
        ca_certificate_pem=ca_pem,
    )


def list_certificates(db: Session) -> list[CertificateResponse]:
    """List all registered X.509 certificates with computed validity status."""
    rows = list(
        db.scalars(select(SecurityCertificate).order_by(SecurityCertificate.issued_at.desc()))
    )
    return [to_certificate_response(row) for row in rows]


def get_certificate_pem(
    db: Session, storage: LocalFileStorage, cert_id: uuid.UUID
) -> tuple[bytes, str]:
    """Return ONLY public PEM certificate bytes and filename."""
    row = db.get(SecurityCertificate, cert_id)
    if row is None:
        raise NotFoundError("cert_not_found")
    pem_bytes = storage.read_bytes(row.cert_storage_key)
    return pem_bytes, f"{row.cert_type}_{row.serial_number}.pem"


def revoke_certificate(
    db: Session,
    cert_id: uuid.UUID,
    actor_user: User,
    reason: str | None = None,
) -> CertificateResponse:
    """Revoke an existing certificate and log the action to audit_log."""
    row = db.get(SecurityCertificate, cert_id)
    if row is None:
        raise NotFoundError("cert_not_found")
    if row.revoked_at is not None:
        raise ConflictError("cert_already_revoked")

    row.revoked_at = utcnow()
    row.revocation_reason = reason.strip() if reason else "Revoked by administrator"
    try:
        db.add(row)
        db.add(
            AuditLog(
                user_id=actor_user.id,
                device_id=row.device_id,
                action="cert.revoke",
                entity_type="security_certificate",
                entity_id=row.id,
                details={
                    "serial_number": row.serial_number,
                    "reason": row.revocation_reason,
                },
            )
        )
        db.commit()
        db.refresh(row)
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc

    return to_certificate_response(row)
