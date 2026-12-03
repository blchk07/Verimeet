from __future__ import annotations

import argparse
import json
from pathlib import Path

from sqlalchemy import select

from app.core.security import hash_password
from app.db.session import SessionLocal
from app.models.user import User
from app.services import settings_service


def seed_admin(email: str, password: str, full_name: str = "System Administrator") -> None:
    """Idempotently create or promote an active administrator account."""
    normalized = email.strip().lower()
    with SessionLocal() as db:
        settings_service.ensure_default_settings(db)
        user = db.scalar(select(User).where(User.email == normalized))
        if user is None:
            user = User(
                email=normalized,
                password_hash=hash_password(password),
                full_name=full_name.strip(),
                role="admin",
                locale="uk",
                timezone="Europe/Kyiv",
                unit_system="metric",
                is_active=True,
            )
            db.add(user)
            db.commit()
            print(f"Created admin user: {normalized}")
        else:
            user.role = "admin"
            user.is_active = True
            db.add(user)
            db.commit()
            print(f"Promoted existing user to admin: {normalized}")


def export_openapi(output: str) -> None:
    """Export FastAPI OpenAPI 3.1 schema JSON without running the HTTP server."""
    from app.main import app

    out_path = Path(output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    schema = app.openapi()
    out_path.write_text(json.dumps(schema, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Exported OpenAPI schema to {out_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="VeriMeet backend administration CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_seed = sub.add_parser("seed-admin", help="Create or promote an admin user")
    p_seed.add_argument("--email", required=True)
    p_seed.add_argument("--password", required=True)
    p_seed.add_argument("--full-name", default="System Administrator")

    p_openapi = sub.add_parser("export-openapi", help="Write OpenAPI JSON specification")
    p_openapi.add_argument("--output", default="docs/openapi.json")

    args = parser.parse_args()
    if args.command == "seed-admin":
        seed_admin(args.email, args.password, args.full_name)
    elif args.command == "export-openapi":
        export_openapi(args.output)


if __name__ == "__main__":
    main()
