"""Operational commands: ``python -m rr_api.cli seed``.

``seed`` registers the demo service in the allowlist. It is idempotent and safe to run
on every deploy; production would manage the allowlist through Terraform-fed config.
"""

from __future__ import annotations

import argparse
import asyncio

from rr_common.settings import get_settings
from rr_db.engine import make_engine, make_sessionmaker, transaction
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


def main() -> None:
    parser = argparse.ArgumentParser(prog="rr_api.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("seed", help="register the demo checkout service")
    s.add_argument("--project", default="rr-staging")
    s.add_argument("--region", default="us-central1")
    s.add_argument("--env", default="staging")
    s.add_argument("--no-rollback", action="store_true")
    args = parser.parse_args()
    if args.cmd == "seed":
        asyncio.run(seed(args.project, args.region, args.env, not args.no_rollback))


if __name__ == "__main__":
    main()
