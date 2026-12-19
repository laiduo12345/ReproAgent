"""Operator entry point for first setup and emergency reset from a local terminal or SSH."""
import argparse
from getpass import getpass
from os import getenv
from pathlib import Path

from .infrastructure.storage.access import Access
from .infrastructure.storage.database import migrate, resolve_database_path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["init", "reset"])
    parser.add_argument("--password-file", type=Path)
    parser.add_argument("--db-path", default=getenv("REPROAGENT_DB_PATH"))
    args = parser.parse_args()
    database = resolve_database_path(args.db_path)
    if args.password_file:
        secret = args.password_file.read_text(encoding="utf-8-sig").rstrip("\r\n")
    else:
        secret = getpass("New instance password (12-256 characters): ")
        if secret != getpass("Confirm: "):
            parser.error("Passwords do not match.")
    migrate(database)
    try:
        Access(database).configure(secret, reset=args.action == "reset")
    except ValueError as error:
        parser.error(str(error))
    print(f"Updated access to {database}. Previous sessions revoked.")


if __name__ == "__main__":
    main()
