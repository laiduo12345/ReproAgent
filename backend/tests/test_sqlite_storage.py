import sqlite3
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier

from reproagent.infrastructure.storage import connect, migrate


TABLES = {
    "pending_uploads", "run_artifacts", "instance_access", "client_sessions", "extension_receipts",
    "tasks", "messages", "goal_versions", "package_versions", "confirmations", "runs",
    "jobs", "sandboxes", "events", "artifacts", "budget_ledger", "settings", "review_drafts", "research_outcomes", "plan_history",
    "sandbox_cleanups", "clarification_turns",
}


def table_names(db: sqlite3.Connection) -> set[str]:
    return {
        name
        for name, in db.execute(
            "SELECT name FROM sqlite_schema WHERE type = 'table' AND name NOT GLOB 'sqlite_*'"
        )
    }


class SQLiteStorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = Path(self.enterContext(TemporaryDirectory()))
        self.database = self.temp / "var" / "reproagent.sqlite3"

    def test_cli_initializes_empty_var_and_preserves_data_when_repeated(self) -> None:
        self.database.parent.mkdir()
        command = [
            sys.executable, "-m", "reproagent.infrastructure.storage",
            "migrate", "--db-path", str(self.database),
        ]
        first = subprocess.run(command, capture_output=True, text=True, timeout=15)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("schema version 15", first.stdout)

        with closing(connect(self.database)) as db:
            self.assertEqual(table_names(db), TABLES)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            db.execute("INSERT INTO settings VALUES ('example', 'true', 1000)")

        second = subprocess.run(command, capture_output=True, text=True, timeout=15)
        self.assertEqual(second.returncode, 0, second.stderr)
        with closing(connect(self.database)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (15,))
            self.assertEqual(db.execute("SELECT value_json FROM settings").fetchall(), [("true",)])

    def test_both_version_14_variants_upgrade_without_losing_existing_state(self):
        migrations = files("reproagent.infrastructure.storage").joinpath("migrations")
        self.database.parent.mkdir()
        for original in ("0014_resources.sql", "0015_access.sql"):
            with self.subTest(original=original):
                path = self.database.with_name(original + ".sqlite3")
                with closing(sqlite3.connect(path, autocommit=True)) as db:
                    for script in sorted(migrations.iterdir(), key=lambda p: p.name):
                        if script.name.endswith(".sql") and (script.name[:4] <= "0013" or script.name == original):
                            db.executescript(script.read_text(encoding="utf-8"))
                    db.execute("INSERT INTO settings VALUES ('marker', 'true', 1)")
                    if original == "0015_access.sql":
                        db.execute("INSERT INTO instance_access VALUES (1,'app','hash')")
                        db.execute("INSERT INTO client_sessions VALUES ('session','origin',100)")
                        db.execute("INSERT INTO extension_receipts VALUES ('request','payload',100)")
                    db.execute("PRAGMA user_version = 14")
                for _ in range(2):
                    self.assertEqual(migrate(path), 15)
                with closing(connect(path)) as db:
                    self.assertEqual(table_names(db), TABLES)
                    self.assertEqual(db.execute("SELECT value_json FROM settings WHERE key='marker'").fetchone(), ("true",))
                    db.execute("SELECT disk_bytes,peak_disk FROM sandboxes")
                    self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                    if original == "0015_access.sql":
                        self.assertEqual(db.execute("SELECT instance_id FROM instance_access").fetchone(), ("app",))
                        self.assertEqual(db.execute("SELECT digest FROM client_sessions").fetchone(), ("session",))
                        self.assertEqual(db.execute("SELECT payload_hash FROM extension_receipts").fetchone(), ("payload",))

    def test_incomplete_version_14_is_not_marked_as_migrated(self):
        migrate(self.database)
        with closing(connect(self.database)) as db:
            db.execute("DROP TABLE extension_receipts")
            db.execute("PRAGMA user_version = 14")
        with self.assertRaisesRegex(sqlite3.OperationalError, "Incomplete schema version 14"):
            migrate(self.database)
        with closing(connect(self.database)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (14,))

    def test_v1_upgrade_preserves_tasks_and_adds_review_drafts(self) -> None:
        self.database.parent.mkdir()
        initial = files("reproagent.infrastructure.storage").joinpath("migrations/0001_initial.sql")
        with closing(sqlite3.connect(self.database, autocommit=True)) as db:
            db.executescript(initial.read_text(encoding="utf-8"))
            db.execute("INSERT INTO tasks (task_id, revision, created_at, updated_at) VALUES ('old', 4, 10, 30)")
            db.execute("PRAGMA user_version = 1")

        self.assertEqual(migrate(self.database), 15)
        with closing(connect(self.database)) as db:
            self.assertEqual(db.execute("SELECT task_id, revision FROM tasks").fetchall(), [("old", 4)])
            self.assertEqual(db.execute("SELECT count(*) FROM review_drafts").fetchone(), (0,))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])


    def test_v4_active_sandbox_keeps_its_original_worker_after_job_reassignment(self):
        from reproagent.infrastructure.storage.sandbox_control import SandboxControl, now_ms

        self.database.parent.mkdir()
        migrations = files("reproagent.infrastructure.storage").joinpath("migrations")
        with closing(sqlite3.connect(self.database, autocommit=True)) as db:
            for migration in sorted(migrations.iterdir(), key=lambda path: path.name):
                if migration.name.endswith(".sql") and migration.name[:4] <= "0004":
                    db.executescript(migration.read_text(encoding="utf-8"))
            db.execute("PRAGMA user_version = 4")
            db.execute("INSERT INTO tasks (task_id,created_at,updated_at) VALUES ('t',0,0)")
            db.execute("""
                INSERT INTO jobs (task_id, job_id, operation_id, kind, status, worker_id, lease_expires_at,
                                  created_at, updated_at)
                VALUES ('t','j','op','execute','RUNNING','w1',?,0,0)
            """, (now_ms() + 60_000,))
            db.execute("""
                INSERT INTO sandboxes (sandbox_id,task_id,job_id,status,quota,ttl_expires_at,created_at,updated_at)
                VALUES ('old','t','j','ACTIVE','{}',?,0,0), ('manual','t',NULL,'READY','{}',?,0,0)
            """, (now_ms() + 60_000, now_ms() + 60_000))
        migrate(self.database)
        control = SandboxControl(self.database)
        self.assertEqual(control.due(), [])
        with closing(connect(self.database)) as db:
            self.assertEqual(db.execute("SELECT lease_owner FROM sandboxes WHERE sandbox_id='old'").fetchone(), ("w1",))
            db.execute("UPDATE jobs SET status='QUEUED', worker_id=NULL, lease_expires_at=NULL")
            db.execute("UPDATE jobs SET status='RUNNING', worker_id='w2', lease_expires_at=?", (now_ms() + 60_000,))
        self.assertEqual(control.due(), ["old"])
        self.assertEqual(control.claim("old").reason, "lease_lost")

    def test_v6_upgrade_keeps_old_sandbox_times_unknown_except_for_confirmed_retention(self):
        self.database.parent.mkdir()
        migrations = files("reproagent.infrastructure.storage").joinpath("migrations")
        with closing(sqlite3.connect(self.database, autocommit=True)) as db:
            for migration in sorted(migrations.iterdir(), key=lambda path: path.name):
                if migration.name.endswith(".sql") and migration.name[:4] <= "0006":
                    db.executescript(migration.read_text(encoding="utf-8"))
            db.execute("PRAGMA user_version = 6")
            db.execute("INSERT INTO tasks (task_id,created_at,updated_at) VALUES ('task',0,0)")
            db.execute("""
                INSERT INTO sandboxes (sandbox_id,task_id,status,quota,ttl_expires_at,created_at,updated_at,retained_at)
                VALUES ('active','task','ACTIVE','{}',100,1,30,NULL), ('kept','task','STOPPED','{}',100,1,40,20)
            """)
        self.assertEqual(migrate(self.database), 15)
        with closing(connect(self.database)) as db:
            self.assertEqual(db.execute(
                "SELECT sandbox_id, started_at, stopped_at FROM sandboxes ORDER BY sandbox_id"
            ).fetchall(), [("active", None, None), ("kept", None, 20)])

    def test_v9_upgrade_preserves_unknown_cost_on_existing_model_charges(self):
        from reproagent.infrastructure.storage.budget_ledger import SQLiteBudgetLedger

        self.database.parent.mkdir()
        migrations = files("reproagent.infrastructure.storage").joinpath("migrations")
        with closing(sqlite3.connect(self.database, autocommit=True)) as db:
            for migration in sorted(migrations.iterdir(), key=lambda path: path.name):
                if migration.name.endswith(".sql") and migration.name[:4] <= "0009":
                    db.executescript(migration.read_text(encoding="utf-8"))
            db.execute("PRAGMA user_version = 9")
            db.execute("INSERT INTO tasks (task_id,created_at,updated_at) VALUES ('task',0,0)")
            db.execute("""
                INSERT INTO budget_ledger (reservation_id,task_id,operation_id,estimate_json,usage_json,
                                           reserved_at,settled_at,category,cost_known)
                VALUES ('ticket','task','op','{"tokens":5}','{"tokens":4}',1,2,'model',0)
            """)
        self.assertEqual(migrate(self.database), 15)
        bill = SQLiteBudgetLedger(self.database).read("task")
        self.assertEqual(bill.used.tokens, 4)
        self.assertIsNone(bill.used.cost_usd_micros)
        self.assertEqual(bill.charges[0].reservation_id, "ticket")

    def test_connections_share_data_and_apply_pragmas(self) -> None:
        migrate(self.database)
        writer = self.enterContext(closing(connect(self.database)))
        reader = self.enterContext(closing(connect(self.database)))
        for db in (writer, reader):
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone(), ("wal",))
            self.assertEqual(db.execute("PRAGMA synchronous").fetchone(), (1,))
            self.assertEqual(db.execute("PRAGMA busy_timeout").fetchone(), (5000,))
            self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone(), (1,))

        writer.execute("BEGIN IMMEDIATE")
        writer.execute("INSERT INTO settings VALUES ('example', '42', 1000)")
        self.assertEqual(reader.execute("SELECT value_json FROM settings").fetchall(), [])
        writer.execute("COMMIT")
        self.assertEqual(reader.execute("SELECT value_json FROM settings").fetchall(), [("42",)])

    def test_opening_connections_does_not_create_database_files(self) -> None:
        self.database.parent.mkdir()
        with self.assertRaises(sqlite3.OperationalError):
            connect(self.database)
        self.assertFalse(self.database.exists())

    def test_initial_schema_has_indexes_for_queue_lifecycle_and_replay(self) -> None:
        migrate(self.database)
        expected = {
            "messages_task_seq": ("task_id", "seq"),
            "jobs_claim_order": ("status", "created_at", "job_id"),
            "jobs_lease_expiry": ("status", "lease_expires_at"),
            "sandboxes_job": ("task_id", "job_id"),
            "sandboxes_ttl_expiry": ("status", "ttl_expires_at"),
            "events_task_seq": ("task_id", "seq"),
        }
        with closing(connect(self.database)) as db:
            for name, columns in expected.items():
                with self.subTest(index=name):
                    index = db.execute("SELECT name FROM pragma_index_info(?)", (name,))
                    self.assertEqual(tuple(column for column, in index), columns)

    def test_confirmations_bind_the_task_version_and_hash(self) -> None:
        migrate(self.database)
        with closing(connect(self.database)) as db:
            db.execute("INSERT INTO tasks (task_id, created_at, updated_at) VALUES ('a', 10, 10)")
            db.execute("INSERT INTO tasks (task_id, created_at, updated_at) VALUES ('b', 10, 10)")
            digest = "a" * 64
            db.execute("INSERT INTO goal_versions VALUES ('a', 'goal', 1, ?, '{}', 10)", (digest,))
            insert_confirmation = """
                INSERT INTO confirmations
                    (confirmation_id, task_id, target_kind, goal_id, target_version,
                     target_content_hash, channel, confirmed_at)
                VALUES ('c', ?, 'goal', 'goal', ?, ?, 'button', 20)
            """
            for target in (("b", 1, digest), ("a", 2, digest), ("a", 1, "b" * 64)):
                with self.subTest(target=target), self.assertRaises(sqlite3.IntegrityError):
                    db.execute(insert_confirmation, target)
            db.execute(insert_confirmation, ("a", 1, digest))
            self.assertEqual(db.execute("SELECT count(*) FROM confirmations").fetchone(), (1,))

    def test_jobs_store_the_lease_as_a_pair_and_link_to_sandboxes(self) -> None:
        migrate(self.database)
        with closing(connect(self.database)) as db:
            db.execute("INSERT INTO tasks (task_id, created_at, updated_at) VALUES ('task', 10, 10)")
            db.execute("""
                INSERT INTO jobs (job_id, task_id, operation_id, kind, created_at, updated_at)
                VALUES ('job', 'task', 'operation', 'execute', 10, 10)
            """)
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE jobs SET status = 'RUNNING', worker_id = 'worker'")
            db.execute("""
                UPDATE jobs SET status = 'RUNNING', worker_id = 'worker', lease_expires_at = 100
            """)
            db.execute("""
                INSERT INTO sandboxes (sandbox_id, task_id, job_id, quota, ttl_expires_at,
                                       created_at, updated_at)
                VALUES ('sandbox', 'task', 'job', '{"cpu_millicores": 500,"memory_bytes": 1024}',
                        200, 20, 20)
            """)
            self.assertEqual(db.execute("""
                SELECT s.sandbox_id, s.status, s.retention_policy
                FROM jobs j JOIN sandboxes s USING (task_id, job_id)
                WHERE j.status = 'RUNNING' AND j.lease_expires_at <= 100
            """).fetchall(), [("sandbox", "CREATING", "destroy_on_stop")])

    def test_events_have_unique_ids_and_an_increasing_replay_cursor(self) -> None:
        migrate(self.database)
        with closing(connect(self.database)) as db:
            db.execute("INSERT INTO tasks (task_id, created_at, updated_at) VALUES ('task', 10, 10)")
            append_event = """
                INSERT INTO events (event_id, task_id, type, timestamp, payload_json)
                VALUES (?, 'task', 'status', 10, '{}') RETURNING seq
            """
            before, = db.execute(append_event, ("first",)).fetchone()
            after, = db.execute(append_event, ("second",)).fetchone()
            self.assertGreater(after, before)
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(append_event, ("second",))
            self.assertEqual(db.execute("""
                SELECT event_id FROM events WHERE task_id = 'task' AND seq > ? ORDER BY seq
            """, (before,)).fetchall(), [("second",)])

    def test_failed_migration_rolls_back_the_schema_and_allows_retry(self) -> None:
        self.database.parent.mkdir()
        with closing(sqlite3.connect(self.database, autocommit=True)) as db:
            db.execute("CREATE TABLE events (original TEXT)")
            db.execute("INSERT INTO events VALUES ('preserve')")

        with self.assertRaisesRegex(sqlite3.OperationalError, "events already exists"):
            migrate(self.database)
        with closing(connect(self.database)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (0,))
            self.assertEqual(table_names(db), {"events"})
            self.assertEqual(db.execute("SELECT original FROM events").fetchall(), [("preserve",)])
            self.assertEqual(db.execute("SELECT name FROM sqlite_schema WHERE type = 'index'").fetchall(), [])
            db.execute("DROP TABLE events")
        self.assertEqual(migrate(self.database), 15)

    def test_v11_failed_replies_keep_their_user_input_after_migration(self):
        migrations = files("reproagent.infrastructure.storage").joinpath("migrations")
        self.database.parent.mkdir()
        with closing(sqlite3.connect(self.database, autocommit=True)) as db:
            for file in sorted(migrations.iterdir(), key=lambda item: item.name):
                if file.name.endswith(".sql") and file.name[:4] <= "0011":
                    db.executescript(file.read_text(encoding="utf-8"))
            db.execute("PRAGMA user_version=11")
            db.execute("INSERT INTO tasks(task_id,created_at,updated_at) VALUES ('task',1,1)")
            db.execute("""INSERT INTO messages(message_id,task_id,role,text,created_at)
                          VALUES ('user','task','user','test',1), ('reply','task','assistant','error',2)""")
            db.execute("INSERT INTO clarification_turns VALUES ('user','task','reply','failed')")
        self.assertEqual(migrate(self.database), 15)
        with closing(connect(self.database)) as db:
            self.assertEqual(db.execute(
                "SELECT turn_id,input_id,reply_id,status FROM clarification_turns"
            ).fetchall(), [("user", "user", "reply", "failed")])
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_newer_schema_is_rejected(self) -> None:
        migrate(self.database)
        with closing(connect(self.database)) as db:
            db.execute("PRAGMA user_version = 16")
        with self.assertRaisesRegex(sqlite3.OperationalError, "Unsupported database schema version 16"):
            migrate(self.database)
        with closing(connect(self.database)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (16,))

    def test_concurrent_initializers_serialize_migration(self) -> None:
        def initialize(database: Path, barrier: Barrier) -> int:
            barrier.wait(timeout=5)
            return migrate(database)

        with ThreadPoolExecutor(max_workers=2) as pool:
            for trial in range(8):
                database = self.temp / str(trial) / "var" / "reproagent.sqlite3"
                barrier = Barrier(2)
                attempts = [pool.submit(initialize, database, barrier) for _ in range(2)]
                self.assertEqual([attempt.result(timeout=15) for attempt in attempts], [15, 15])
                with closing(connect(database)) as db:
                    self.assertEqual(table_names(db), TABLES)
