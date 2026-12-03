from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import padding
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tests.conftest import create_admin_and_login


def test_x509_ca_server_iot_certificates_and_token_rotation(
    client: TestClient, db_session: Session
) -> None:
    _, admin_token = create_admin_and_login(client, db_session, email="pki_admin@nure.ua")
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    # Register an IoT device (Raspberry Pi Zero 2 W)
    dev = client.post(
        "/api/v1/devices",
        headers=admin_headers,
        json={"name": "RPi Zero 2 W Main", "hardware_id": "rpi-zero2w-sec01"},
    ).json()
    device_id = dev["id"]
    old_token = dev["device_token"]

    # Issuing server cert before Root CA init returns 422
    no_ca = client.post("/api/v1/admin/certificates/server", headers=admin_headers, json={})
    assert no_ca.status_code == 422
    assert no_ca.json()["error_code"] == "ca_not_initialized"

    # Initialize Root CA (idempotent)
    ca_first = client.post(
        "/api/v1/admin/certificates/ca",
        headers=admin_headers,
        json={"common_name": "VeriMeet Test Root CA"},
    )
    assert ca_first.status_code == 201
    assert ca_first.json()["created"] is True

    ca_second = client.post(
        "/api/v1/admin/certificates/ca",
        headers=admin_headers,
        json={"common_name": "VeriMeet Test Root CA"},
    )
    assert ca_second.status_code == 201
    assert ca_second.json()["created"] is False

    # Issue HTTPS server certificate and verify signature against Root CA
    srv = client.post(
        "/api/v1/admin/certificates/server",
        headers=admin_headers,
        json={"common_name": "api.verimeet.local", "san_dns": ["api.verimeet.local", "localhost"]},
    )
    assert srv.status_code == 201, srv.text
    srv_data = srv.json()
    assert "BEGIN PRIVATE KEY" in srv_data["private_key_pem"]

    ca_cert = x509.load_pem_x509_certificate(srv_data["ca_certificate_pem"].encode("utf-8"))
    srv_cert = x509.load_pem_x509_certificate(srv_data["certificate_pem"].encode("utf-8"))
    ca_cert.public_key().verify(
        srv_cert.signature,
        srv_cert.tbs_certificate_bytes,
        padding.PKCS1v15(),
        srv_cert.signature_hash_algorithm,
    )

    # Issue IoT client mTLS certificate bound to hardware_id
    iot_cert_resp = client.post(
        f"/api/v1/admin/certificates/device/{device_id}",
        headers=admin_headers,
        json={"valid_days": 365},
    )
    assert iot_cert_resp.status_code == 201, iot_cert_resp.text
    iot_cert_id = iot_cert_resp.json()["certificate"]["id"]
    assert iot_cert_resp.json()["certificate"]["common_name"] == "rpi-zero2w-sec01"

    # Public PEM download must NEVER contain private key
    pem_dl = client.get(
        f"/api/v1/admin/certificates/{iot_cert_id}/pem", headers=admin_headers
    )
    assert pem_dl.status_code == 200
    assert "BEGIN CERTIFICATE" in pem_dl.text
    assert "PRIVATE KEY" not in pem_dl.text

    # Revoke IoT certificate; double revocation returns 409
    rev = client.post(
        f"/api/v1/admin/certificates/{iot_cert_id}/revoke",
        headers=admin_headers,
        json={"reason": "Device replaced"},
    )
    assert rev.status_code == 200
    assert rev.json()["status"] == "revoked"
    assert (
        client.post(
            f"/api/v1/admin/certificates/{iot_cert_id}/revoke",
            headers=admin_headers,
            json={},
        ).status_code
        == 409
    )

    # Rotate IoT device token -> old token immediately rejected (401), new token works (200)
    rot = client.post(f"/api/v1/devices/{device_id}/rotate-token", headers=admin_headers)
    assert rot.status_code == 200
    new_token = rot.json()["device_token"]
    assert new_token != old_token

    assert (
        client.post(
            "/api/v1/device/heartbeat",
            headers={"X-Device-Token": old_token},
            json={"storage_free_mb": 4096, "is_recording": False},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v1/device/heartbeat",
            headers={"X-Device-Token": new_token},
            json={"storage_free_mb": 4096, "is_recording": False},
        ).status_code
        == 200
    )
