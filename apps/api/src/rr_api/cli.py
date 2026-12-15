"""Operational commands: ``python -m rr_api.cli seed`` and ``... token``.

``seed`` registers the demo service in the allowlist. It is idempotent and safe to run
on every deploy; production would manage the allowlist through Terraform-fed config.
"""

from __future__ import annotations

import argparse
import asyncio
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.dialects.postgresql import insert

from rr_api.auth import mint_dev_token
from rr_common.settings import get_settings
from rr_db.engine import make_engine, make_sessionmaker, transaction
from rr_db.models import Operator
from rr_db.repositories import upsert_service


async def seed(project: str, region: str, env: str, rollback_enabled: bool) -> None:
    engine = make_engine(get_settings().database_url)
    try:
        async with transaction(make_sessionmaker(engine)) as session:
            svc = await upsert_service(
                session,
                project=project,
                region=region,
                env=env,
                name="checkout",
                owner="payments-team",
                rollback_enabled=rollback_enabled,
                probe_id="checkout-synthetic",
            )
        print(f"service checkout registered: {svc.id} ({project}/{region}/{env})")
    finally:
        await engine.dispose()


async def upsert_operator(subject: str, email: str, role: str) -> None:
    engine = make_engine(get_settings().database_url)
    try:
        async with transaction(make_sessionmaker(engine)) as session:
            await session.execute(
                insert(Operator)
                .values(id=uuid.uuid4(), subject=subject, email=email, role=role)
                .on_conflict_do_update(
                    index_elements=["subject"], set_={"email": email, "role": role}
                )
            )
    finally:
        await engine.dispose()


def token(subject: str, email: str, role: str, hours: float) -> None:
    """Register a dev operator and print an HS256 token for it (AUTH_MODE=dev only)."""
    settings = get_settings()
    if settings.auth_mode != "dev":
        raise SystemExit("token minting is only for AUTH_MODE=dev; use Supabase sign-in")
    asyncio.run(upsert_operator(subject, email, role))
    print(mint_dev_token(settings, subject, email, datetime.now(UTC), timedelta(hours=hours)))


def main() -> None:
    parser = argparse.ArgumentParser(prog="rr_api.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("seed", help="register the demo checkout service")
    s.add_argument("--project", default="rr-staging")
    s.add_argument("--region", default="us-central1")
    s.add_argument("--env", default="staging")
    s.add_argument("--no-rollback", action="store_true")
    t = sub.add_parser("token", help="register a dev operator and print a dev JWT")
    t.add_argument("--subject", default="dev-operator")
    t.add_argument("--email", default="operator@example.com")
    t.add_argument("--role", choices=["viewer", "operator"], default="operator")
    t.add_argument("--hours", type=float, default=12.0)
    args = parser.parse_args()
    if args.cmd == "seed":
        asyncio.run(seed(args.project, args.region, args.env, not args.no_rollback))
    elif args.cmd == "token":
        token(args.subject, args.email, args.role, args.hours)


if __name__ == "__main__":
    main()
