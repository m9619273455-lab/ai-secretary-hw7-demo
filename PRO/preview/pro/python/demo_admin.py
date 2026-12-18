"""Owner-only management for the isolated public demo database."""

import argparse
from dataclasses import replace
import json
import os
from uuid import UUID

from app.config import get_settings
from app.database import create_db_engine, create_session_factory
from app.demo_budget import DemoBudget, DemoDenied, STAGE_MAX
from sqlalchemy.engine import make_url


def owner_budget():
    try:
        url = make_url(os.environ["HW7_DEMO_ADMIN_DATABASE_URL"])
        if (url.get_backend_name() != "postgresql" or url.database != "hw7_demo"
                or not url.host or not url.host.endswith(".neon.tech")):
            raise ValueError
        import certifi
        target = url.set(drivername="postgresql+psycopg", query={
            "sslmode": "verify-full", "sslrootcert": certifi.where(), "connect_timeout": "8",
        })
        settings = replace(get_settings(), database_url=target)
        return DemoBudget(create_session_factory(create_db_engine(settings)))
    except Exception:
        raise SystemExit("Ожидается выделенное защищённое подключение владельца к hw7_demo") from None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["status", "pause", "resume", "set", "reconcile"])
    parser.add_argument("--reason")
    parser.add_argument("--units", type=int)
    parser.add_argument("--micro-usd", type=int)
    parser.add_argument("--operation", type=UUID)
    parser.add_argument("--stage", choices=STAGE_MAX)
    args = parser.parse_args()
    budget = owner_budget()
    try:
        if args.action != "status":
            budget.admin(args.action, args.reason, units=args.units, money=args.micro_usd,
                         operation=str(args.operation) if args.operation else None,
                         stage=args.stage, actual=args.micro_usd)
        print(json.dumps(budget.snapshot(), ensure_ascii=False))
    except (DemoDenied, ValueError) as err:
        raise SystemExit(str(err)) from None
