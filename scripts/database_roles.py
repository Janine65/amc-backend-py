"""Apply or verify database grants without starting the application."""

import argparse
import asyncio
from pathlib import Path
from typing import Literal

import asyncpg

from app.core.database import get_engine


async def run(operation: Literal["grant", "verify"]) -> None:
    filename = "grant_database_roles.sql" if operation == "grant" else "verify_database_roles.sql"
    sql = Path(__file__).with_name(filename).read_text(encoding="utf-8")
    engine = get_engine()
    try:
        async with engine.connect() as connection:
            raw = await connection.get_raw_connection()
            driver = raw.driver_connection
            if not isinstance(driver, asyncpg.Connection):
                raise RuntimeError("Database role scripts require the asyncpg driver")
            await driver.execute(sql)
        print(f"Database role {operation} completed successfully.")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("grant", "verify"))
    args = parser.parse_args()
    asyncio.run(run(args.operation))
