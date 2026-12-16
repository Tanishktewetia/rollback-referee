"""``python -m rr_sim.director``: run the scenario matrix (see ``rr_sim.director.run``)."""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from rr_sim.director.run import run
from rr_sim.director.scenarios import by_id


def main() -> None:
    p = argparse.ArgumentParser(prog="rr_sim.director")
    p.add_argument("--api", default="http://localhost:8100")
    p.add_argument("--cloud", default="http://localhost:9100")
    p.add_argument(
        "--database-url", default="postgresql+asyncpg://referee:referee@localhost:5544/referee"
    )
    p.add_argument("--only", nargs="*", help="scenario ids to run (default: all)")
    p.add_argument("--backfill", type=int, default=40, help="synthetic baseline minutes (0: none)")
    p.add_argument("--warmup", type=float, default=150, help="seconds of live traffic first")
    p.add_argument("--chaos", action="store_true", help="kill/restart containers mid-run")
    p.add_argument("--out", default="sim/results")
    p.add_argument("--label", default="scenarios")
    a = p.parse_args()
    ok = asyncio.run(
        run(
            by_id(a.only),
            api_url=a.api,
            cloud_url=a.cloud,
            database_url=a.database_url,
            backfill=a.backfill,
            warmup_s=a.warmup,
            with_chaos=a.chaos,
            out_dir=Path(a.out),
            label=a.label,
        )
    )
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
