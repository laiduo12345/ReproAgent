"""Open file-backed SQLite connections and apply bundled SQL migrations."""

import sqlite3
from contextlib import closing
from importlib.resources import files
from os.path import abspath
from pathlib import Path
from time import monotonic, sleep

_BUSY_TIMEOUT_MS = 5000
_MIGRATIONS = ("0001_initial.sql", "0002_review_drafts.sql", "0003_message_sources.sql",
               "0004_research_outcomes.sql", "0005_sandbox_supervision.sql", "0006_cleanup_claims.sql",
               "0007_sandbox_metrics.sql", "0008_budget_operations.sql", "0009_plan_history.sql",
               "0010_budget_settled_cost.sql", "0011_clarifications.sql", "0012_clarification_retries.sql",
               "0013_uploads.sql", "0014_resources.sql", "0015_access.sql")


def resolve_database_path(path: str | Path | None = None) -> Path:
    if path is not None:
        return Path(abspath(Path(path).expanduser()))
    backend = Path(__file__).resolve().parents[4]
    if backend.name != "backend" or not (backend / "pyproject.toml").is_file():
        raise ValueError("Specify a database path when running outside a source checkout.")
    return backend.parent / "var" / "reproagent.sqlite3"


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    """Open an existing database. Callers close connections and use explicit SQL transactions."""
    return _connect(resolve_database_path(path), create=False)


def _connect(database: Path, *, create: bool) -> sqlite3.Connection:
    access = "rwc" if create else "rw"
    connection = sqlite3.connect(f"{database.as_uri()}?mode={access}", uri=True, autocommit=True)
    try:
        connection.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
        mode = _enable_wal(connection)
        if mode != "wal":
            raise sqlite3.OperationalError(f"Could not enable WAL for {database} (mode: {mode}).")
        connection.execute("PRAGMA synchronous = NORMAL")
        connection.execute("PRAGMA foreign_keys = ON")
    except BaseException:
        connection.close()
        raise
    return connection


def _enable_wal(connection: sqlite3.Connection) -> str:
    # A simultaneous first open can return SQLITE_BUSY without invoking the busy handler.
    deadline = monotonic() + _BUSY_TIMEOUT_MS / 1000
    while True:
        try:
            mode, = connection.execute("PRAGMA journal_mode = WAL").fetchone()
            return mode
        except sqlite3.OperationalError as error:
            if error.sqlite_errorcode != sqlite3.SQLITE_BUSY or monotonic() >= deadline:
                raise
            sleep(0.025)


def _pending_migrations(connection: sqlite3.Connection, version: int) -> tuple[str, ...]:
    if version != 14:
        return _MIGRATIONS[version:]

    # Two pre-merge builds shipped different schemas with user_version 14.
    # Identify complete signatures under the migration transaction before executing DDL.
    resource_columns = {
        "sandboxes": {"disk_bytes", "layer_bytes", "peak_cpu", "peak_memory", "peak_disk", "resource_stop"},
        "runs": {"peak_disk", "resource_stop"},
        "run_artifacts": {"run_id", "artifact_id"},
    }
    access_columns = {
        "instance_access": {"singleton", "instance_id", "password_hash"},
        "client_sessions": {"digest", "origin", "expires"},
        "extension_receipts": {"submission_id", "payload_hash", "created_at"},
    }
    def installed(signature):
        found = set()
        expected = {(table, column) for table, columns in signature.items() for column in columns}
        for table in signature:
            found.update((table, name) for name, in connection.execute(
                "SELECT name FROM pragma_table_info(?)", (table,)
            ))
        if expected <= found:
            return True
        if found & expected or any(name not in {"sandboxes", "runs"} for name, _ in found):
            raise sqlite3.OperationalError("Incomplete schema version 14. Restore the database backup.")
        return False

    resources = installed(resource_columns)
    access = installed(access_columns)
    if not resources and not access:
        raise sqlite3.OperationalError("Unknown schema version 14. Restore the database backup.")
    missing = () if resources and access else (_MIGRATIONS[14 if resources else 13],)
    return missing + _MIGRATIONS[15:]


def migrate(path: str | Path | None = None) -> int:
    """Create the database directory and upgrade its schema to the latest version."""
    database = resolve_database_path(path)
    database.parent.mkdir(parents=True, exist_ok=True)
    with closing(_connect(database, create=True)) as connection:
        # Rebuilding a referenced table requires foreign keys off on this connection.
        # Verify the entire database before committing any upgrade.
        connection.execute("PRAGMA foreign_keys = OFF")
        # Take the write lock before reading the version, so concurrent invocations agree.
        connection.execute("BEGIN IMMEDIATE")
        version, = connection.execute("PRAGMA user_version").fetchone()
        latest = len(_MIGRATIONS)
        if not 0 <= version <= latest:
            raise sqlite3.OperationalError(
                f"Unsupported database schema version {version}. This build supports versions 0–{latest}."
            )

        migrations = files(__package__).joinpath("migrations")
        for migration in _pending_migrations(connection, version):
            # autocommit=True lets executescript run inside the explicit transaction.
            # Migration files contain DDL and data changes only, with no transaction control.
            connection.executescript(migrations.joinpath(migration).read_text(encoding="utf-8"))
        if version < latest:
            if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise sqlite3.IntegrityError("Migration left an invalid foreign key.")
            connection.execute(f"PRAGMA user_version = {latest}")
        connection.execute("COMMIT")
        # Closing the connection rolls back any open transaction on failure.
        return latest
