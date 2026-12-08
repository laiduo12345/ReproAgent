"""Command-line entry point for SQLite schema migrations."""

import argparse
import sqlite3
from pathlib import Path

from .database import migrate, resolve_database_path


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m reproagent.infrastructure.storage")
    commands = parser.add_subparsers(required=True)
    command = commands.add_parser("migrate", help="initialize or upgrade the SQLite database")
    command.add_argument("--db-path", type=Path, help="override the SQLite database file")
    args = parser.parse_args()

    try:
        database = resolve_database_path(args.db_path)
        version = migrate(database)
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"Migration failed: {error}\n")
    print(f"Database {database} is at schema version {version}.")


if __name__ == "__main__":
    main()
