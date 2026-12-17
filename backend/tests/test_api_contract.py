from pathlib import Path
import re
import unittest

from pydantic import ValidationError

from reproagent.api.events import EventPage, LogEvent, PlanUpdated, TaskEvent
from reproagent.api.main import app, health
from reproagent.api.schemas import PlanConfirmationRequest
from reproagent.infrastructure.storage.events import StoredEvent


EVENT = {
    "event_id": "evt-101",
    "seq": 101,
    "task_id": "task-1",
    "timestamp": "2026-12-08T06:12:00Z",
}
VERSION = {"object_id": "plan-1", "version": 4, "content_hash": "a" * 64}


class ApiContractTests(unittest.TestCase):
    def test_documented_operations_and_errors_match_openapi(self):
        doc = (Path(__file__).resolve().parents[2] / "docs/api.md").read_text(encoding="utf-8")
        schema = app.openapi()
        methods = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}
        operations = {
            f"{method.upper()} {path}": operation
            for path, item in schema["paths"].items()
            for method, operation in item.items() if method in methods
        }
        documented = set(re.findall(r"`([A-Z]+ /api/[^`\s]+)`", doc))
        self.assertSetEqual(set(operations), documented)

        # Check the status column for routes documented in the lifecycle and sandbox tables.
        for route, status in re.findall(r"^\| `([A-Z]+ /api/[^`]+)` \| `(2\d\d)\b", doc, re.M):
            self.assertIn(status, operations[route]["responses"], route)

        components = schema["components"]
        codes = components["schemas"]["ApiErrorDetail"]["properties"]["code"]["enum"]
        missing = set(codes) - set(re.findall(r"[a-z][a-z0-9_]*", doc))
        self.assertFalse(missing, f"Undocumented API error codes: {sorted(missing)}")
        for name in components.get("securitySchemes", {}):
            self.assertIn(f"`{name}`", doc)

    def test_history_and_stream_export_the_same_discriminated_event(self):
        schema = app.openapi()
        components = schema["components"]["schemas"]
        history = schema["paths"]["/api/tasks/{id}/events"]["get"]
        stream = schema["paths"]["/api/tasks/{id}/events/stream"]["get"]
        self.assertEqual(
            {(parameter["name"], parameter["in"]) for parameter in stream["parameters"]},
            {("id", "path"), ("Last-Event-ID", "header"), ("after_seq", "query")},
        )

        self.assertEqual(
            history["responses"]["200"]["content"]["application/json"]["schema"]["$ref"],
            "#/components/schemas/EventPage",
        )
        event_ref = components["EventPage"]["properties"]["items"]["items"]["$ref"]
        media_types = stream["responses"]["200"]["content"]
        self.assertEqual(set(media_types), {"text/event-stream"})
        self.assertEqual(media_types["text/event-stream"]["x-event-data-schema"]["$ref"], event_ref)
        discriminator = components["TaskEvent"]["discriminator"]
        self.assertEqual(discriminator["propertyName"], "type")
        self.assertEqual(
            set(discriminator["mapping"]),
            {"task.status_changed", "model.changed", "message.added", "goal.updated", "research.progress", "plan.updated",
             "execution.stage_changed", "log", "report.ready", "research.outcome"},
        )

    def test_event_variants_validate_payload_and_run_scope(self):
        plan = {**EVENT, "type": "plan.updated", "payload": {"version": VERSION}}
        log = {
            **EVENT, "event_id": "evt-108", "seq": 108, "run_id": "run-1",
            "type": "log", "payload": {"message": "Environment ready"},
        }
        page = EventPage.model_validate({"items": [plan, log], "next_cursor": None})
        self.assertIsInstance(page.items[0].root, PlanUpdated)
        self.assertIsInstance(page.items[1].root, LogEvent)
        with self.assertRaises(ValidationError):
            TaskEvent.model_validate({**plan, "payload": log["payload"]})
        with self.assertRaises(ValidationError):
            TaskEvent.model_validate({**log, "run_id": None})

    def test_runless_logs_must_match_the_legacy_research_audit(self):
        for channel, message in (
            ("system", "execution read_file completed"),
            ("system", "research search_public completed with private data"),
            ("system", "research unknown_tool denied"),
            ("stdout", "research search_public completed"),
        ):
            event = StoredEvent(
                seq=1, event_id="old", task_id="task", run_id=None, timestamp=1, type="log",
                payload={"channel": channel, "message": message},
            )
            with self.subTest(message=message, channel=channel), self.assertRaises(ValidationError):
                TaskEvent.from_stored(event)

    def test_plan_confirmation_requires_reviewed_revision_and_candidate_selection(self):
        body = {
            "reviewed": VERSION,
            "expected_revision": 7,
            "selected_candidate_ids": ["candidate-1"],
        }
        self.assertEqual(PlanConfirmationRequest.model_validate(body).reviewed.version, 4)
        for invalid in (
            {**body, "reviewed": {**VERSION, "content_hash": "unspecified"}},
            {**body, "expected_revision": -1},
            {**body, "selected_candidate_ids": []},
            {**body, "channel": "conversation"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                PlanConfirmationRequest.model_validate(invalid)

    def test_health_and_downloads_preserve_media_types(self):
        paths = app.openapi()["paths"]
        self.assertIn("200", paths["/api/health"]["get"]["responses"])
        self.assertEqual(health().model_dump(), {"status": "ok"})
        for path, media_type in (
            ("/api/tasks/{id}/artifacts/{artifact_id}", "application/octet-stream"),
            ("/api/tasks/{id}/runs/{run_id}/reproduction-package", "application/zip"),
        ):
            with self.subTest(path=path):
                response = paths[path]["get"]["responses"]["200"]
                self.assertEqual(set(response["content"]), {media_type})
                self.assertEqual(response["content"][media_type]["schema"]["format"], "binary")
                self.assertIn("Content-Disposition", response["headers"])
