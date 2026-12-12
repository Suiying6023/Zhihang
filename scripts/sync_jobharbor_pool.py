"""Synchronize public JobHarbor jobs into the local opportunity pool."""

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.config import Settings  # noqa: E402
from app.db import Database  # noqa: E402
from app.ports.jobharbor import sync_jobharbor_pool  # noqa: E402


async def run(args: argparse.Namespace) -> dict:
    settings = Settings()
    db = Database(settings.database_url)
    try:
        await db.init()
        return await sync_jobharbor_pool(db.session_factory, str(args.jobharbor_db), args.limit)
    finally:
        await db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobharbor-db", type=Path, default=Settings().jobharbor_db_path or None)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    if not args.jobharbor_db:
        parser.error("请设置 JOBHARBOR_DB_PATH 或传入 --jobharbor-db")
    if args.limit is not None and args.limit <= 0:
        parser.error("--limit 须大于 0")
    try:
        result = asyncio.run(run(args))
    except (FileNotFoundError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
