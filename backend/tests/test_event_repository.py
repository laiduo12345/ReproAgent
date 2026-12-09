import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier

from reproagent.infrastructure.storage import DuplicateEventError, EventRepository, connect, migrate


class EventRepositoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.database = Path(self.enterContext(TemporaryDirectory())) / "reproagent.sqlite3"
        migrate(self.database)
        self.events = EventRepository(self.database)
        with closing(connect(self.database)) as db:
            db.executemany(
                "INSERT INTO tasks (task_id, created_at, updated_at) VALUES (?, 10, 10)",
                [("task-a",), ("task-b",)],
            )
            db.execute("""
                INSERT INTO runs (run_id, task_id, kind, created_at, updated_at)
                VALUES ('run-a', 'task-a', 'execute', 10, 10)
            """)

    def append(
        self, event_id: str, *, task_id: str = "task-a", run_id: str | None = None,
        connection: sqlite3.Connection | None = None,
    ):
        return self.events.append(
            event_id=event_id, task_id=task_id, run_id=run_id, type="progress.updated",
            timestamp=1_765_000_000_123, payload={"message": "步骤完成", "steps": [1, 2]},
            connection=connection,
        )

    def test_pagination_and_lookup_are_scoped_to_task(self) -> None:
        first = self.append("a-1")
        other = self.append("b-1", task_id="task-b")
        next_for_task = self.append("a-2", run_id="run-a")
        last = self.append("a-3")

        self.assertLess(first.seq, other.seq)
        self.assertLess(other.seq, next_for_task.seq)
        self.assertEqual(self.events.list_after("task-a", limit=1), [first])
        self.assertEqual(self.events.list_after("task-a", after_seq=first.seq), [next_for_task, last])
        self.assertEqual(self.events.list_after("task-a", after_seq=last.seq), [])
        self.assertEqual(self.events.list_after("task-b"), [other])
        self.assertIsNone(self.events.get_by_event_id("task-b", first.event_id))
        self.assertEqual(self.events.get_by_event_id("task-a", next_for_task.event_id), next_for_task)
        self.assertEqual(next_for_task.run_id, "run-a")
        self.assertEqual(next_for_task.timestamp, 1_765_000_000_123)
        self.assertEqual(next_for_task.payload, {"message": "步骤完成", "steps": [1, 2]})

    def test_duplicate_ids_preserve_the_original_event(self) -> None:
        original = self.append("duplicate")
        with self.assertRaises(DuplicateEventError):
            self.append("duplicate", task_id="task-b")

        self.assertEqual(self.events.list_after("task-a"), [original])
        self.assertEqual(self.events.list_after("task-b"), [])

    def test_inserting_another_tasks_run_surfaces_the_foreign_key_error(self) -> None:
        with self.assertRaises(sqlite3.IntegrityError):
            self.append("wrong-run", task_id="task-b", run_id="run-a")
        self.assertEqual(self.events.list_after("task-b"), [])

    def test_caller_controls_visibility_and_rollback(self) -> None:
        with closing(connect(self.database)) as writer, closing(connect(self.database)) as reader:
            with self.assertRaisesRegex(ValueError, "open transaction"):
                self.append("outside", connection=writer)

            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE tasks SET revision = 1 WHERE task_id = 'task-a'")
            self.append("rolled-back", connection=writer)
            self.assertTrue(writer.in_transaction)
            self.assertEqual(reader.execute("SELECT revision FROM tasks WHERE task_id = 'task-a'").fetchone(), (0,))
            self.assertEqual(self.events.list_after("task-a"), [])
            writer.execute("ROLLBACK")
            self.assertEqual(self.events.list_after("task-a"), [])
            self.assertEqual(reader.execute("SELECT revision FROM tasks WHERE task_id = 'task-a'").fetchone(), (0,))

            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE tasks SET revision = 1 WHERE task_id = 'task-a'")
            committed = self.append("committed", connection=writer)
            writer.execute("COMMIT")
            self.assertEqual(reader.execute("SELECT revision FROM tasks WHERE task_id = 'task-a'").fetchone(), (1,))
            self.assertEqual(self.events.list_after("task-a"), [committed])

    def test_concurrent_writers_get_distinct_cursors(self) -> None:
        barrier = Barrier(4)

        def append_in_parallel(index: int):
            barrier.wait(timeout=5)
            return self.append(f"parallel-{index}")

        with ThreadPoolExecutor(max_workers=4) as pool:
            writes = list(pool.map(append_in_parallel, range(4)))
        self.assertEqual(len({event.seq for event in writes}), 4)
        self.assertEqual(self.events.list_after("task-a"), sorted(writes, key=lambda event: event.seq))
