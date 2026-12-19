"""Opt-in model acceptance against a new local database, using only the five fixture scopes."""

import argparse
import asyncio
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import shlex
import sqlite3
import time

from fastapi.testclient import TestClient
from packaging.requirements import Requirement

from reproagent.api.main import create_app
from reproagent.infrastructure.agent.settings import read_role
from reproagent.infrastructure.storage.database import connect, migrate
from reproagent.worker.runtime import real_worker
from scenarios import BUDGET, CASES, COMMAND, ROOT


def review(case, plan, goal, offline=False):
    env = plan["environment_spec"]
    scope = plan["execution_scope"]
    image = env["base_image"].removeprefix("docker.m.daocloud.io/").removeprefix("docker.io/").removeprefix("library/")
    policy = scope.get("experiment") or {}
    inputs = {name: sha256((ROOT / case.folder / name).read_bytes()).hexdigest()
              for name in ("reproduce.py", case.data)}
    approved = {item["path"]: item["artifact"]["sha256"] for item in plan["verification_oracle"]["files"]}
    if (not inputs.items() <= approved.items() or len(approved) != len(inputs) + 2
            or plan["goal_version"] != goal or image != case.image
            or set(scope["writable_paths"]) != {case.source}
            or scope["setup_network_hosts"] or policy.get("identity") != "container-root"
            or set(policy["sources"]) != ({"pypi"} if case.dependency and not offline else set())
            or policy["variables"] or policy["max_requests"] > 1024 or policy["max_bytes"] > 2 << 30
            or policy["max_seconds"] > 3600 or policy["version"] != 3
            or set(map(Requirement, env["dependencies"])) != set(map(Requirement, case.pins))
            or set(map(Requirement, env.get("fixed_dependencies", []))) != set(map(Requirement, case.fixed))
            or env["memory_bytes"] > 2 * 1024**3 or env["cpu_millicores"] > 2000
            or plan["budget"] != BUDGET or not plan["candidates"]
            or [shlex.split(cmd) for cmd in plan["reproduction_steps"]] != [shlex.split(COMMAND)]):
        raise ValueError("Outside the approved fixture envelope. See the recorded plan.")
    return plan["candidates"][0]["candidate_id"]


def checked(response):
    if not response.is_success:
        raise RuntimeError((response.request.url.path, response.status_code, response.text[:500]))
    return response.json()


def run(case, output, settings, *, offline=False, clarification_only=False):
    output.mkdir(parents=True, exist_ok=False)
    database = output / "tasks.sqlite3"
    migrate(database)

    def record(key, value):
        (output / (key + ".json")).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        return value

    with closing(connect(database)) as db:
        if settings:
            # Copy only catalog references. The source database, tasks and credential store are read-only.
            with closing(sqlite3.connect(settings.resolve().as_uri() + "?mode=ro", uri=True)) as src:
                row = src.execute("SELECT * FROM settings WHERE key='model-catalog'").fetchone()
                if not row:
                    raise ValueError("A configured model catalog is required.")
                db.execute("INSERT INTO settings VALUES (?,?,?)", row)
        roles = ("research",) if clarification_only else ("research", "execution")
        models = {role: read_role(db, role).resolved() for role in roles}
        if any(config.kind != "openai-compatible" for config in models.values()):
            raise ValueError(f"Select an API model for {', '.join(roles)}.")
        record("models", {role: config.destination for role, config in models.items()})

    with TestClient(create_app(database, clarify=None), client=("127.0.0.1", 50020)) as api:
        if not api.app.state.real:
            raise ValueError("Real API mode required.")
        task = checked(api.post("/api/tasks", json={}))
        path = "/api/tasks/" + task["id"]

        def get(route=""):
            return checked(api.get(path + route))

        def post(route, **body):
            return checked(api.post(path + route, json=body))

        inputs = [ROOT / case.folder / name for name in ("reproduce.py", case.data)]
        ids = [checked(api.post(path + "/uploads", files={"file": (p.name, p.read_bytes())}))["upload_id"]
               for p in inputs]
        print(case.folder, task["id"], "clarification", flush=True)
        prompt = (ROOT / case.folder / "prompt.txt").read_text(encoding="utf-8").strip()
        post("/messages", attachment_ids=ids, text=prompt)
        deadline = time.monotonic() + 240
        while (task := get())["clarification_id"]:
            if time.monotonic() > deadline:
                raise TimeoutError("Clarification timeout")
            time.sleep(0.5)
        messages = record("messages", get("/messages"))
        if messages[-1]["role"] != "assistant" or messages[-1].get("generation_status"):
            raise RuntimeError("Model clarification did not finish")
        if clarification_only:
            record("goal-draft", get("/goal"))
            record("task", task)
            if (task["status"], task["waiting_reason"]) not in {("CREATED", None), ("WAITING_USER", "confirm_goal")}:
                raise RuntimeError("Task left clarification unexpectedly")
            with closing(connect(database)) as db:
                for table in ("goal_versions", "package_versions", "jobs"):
                    if db.execute(f"SELECT 1 FROM {table} WHERE task_id = ?", (task["id"],)).fetchone():
                        raise RuntimeError(f"Unexpected {table} entry during clarification")
            return
        # Supply the fixture owner's exact business contract and limits through the editable goal API.
        fields = case.goal()
        if offline and case.dependency:
            fields["environment"][-1]["value"] = "offline"
            fields["constraints"][-1] += " 仅使用本机离线 wheel。"
        goal = record("goal", checked(api.patch(path + "/goal", json={"expected_revision": task["revision"], **fields})))
        ref = dict(object_id=goal["goal_id"], version=goal["version"], content_hash=goal["content_hash"])
        task = get()
        if (goal["task_id"] != task["id"] or goal["budget"] != BUDGET
                or goal["research_mode"] != fields["research_mode"]
                or any(goal[key]["value"] != fields[key] for key in ("goal", "observed_behavior", "expected_behavior"))
                or any([item["value"] for item in goal[key]] != fields[key]
                       for key in ("constraints", "reproduction_steps", "acceptance_criteria"))
                or [dict(name=f["name"], value=f["value"]) for f in goal["environment"]] != fields["environment"]):
            raise ValueError("Unexpected goal or budget")
        record("goal-confirmed", post("/goal/confirm", expected_revision=task["revision"], reviewed=ref))
        worker = real_worker(database)
        for i in range(7):
            task = record(f"task-{i}", get())
            print(case.folder, i, task["status"], task["waiting_reason"], flush=True)
            for route in ("budget", "consent", "runs", "research-outcome"):
                record(route, get("/" + route))
            if task["status"] in ("RESEARCHING", "EXECUTING"):
                if not asyncio.run(worker.run_once()):
                    raise RuntimeError("No runnable job")
            elif task["waiting_reason"] in ("confirm_package", "plan_change"):
                plan = record(f"plan-{i}", get("/plan"))
                candidate = review(case, plan, ref, offline)
                record(f"confirmed-{i}", post("/plan/confirm", expected_revision=task["revision"],
                                              reviewed=plan["reference"], selected_candidate_ids=[candidate]))
            elif task["status"] == "COMPLETED":
                run = path + "/runs/" + task["latest_run_id"]
                record("report", checked(api.get(run + "/report")))
                archive = api.get(run + "/reproduction-package")
                archive.raise_for_status()
                (output / "reproduction.zip").write_bytes(archive.content)
                if not any(r["run_id"] == task["latest_run_id"] and r["verdict"] == "VERIFIED_CONDITIONAL"
                           for r in get("/runs")):
                    raise ValueError("The latest independent verdict did not pass.")
                return
            else:
                raise RuntimeError("Stopped outside the two authorized review steps")
        raise RuntimeError("Exceeded fixture revision limit")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=CASES)
    parser.add_argument("output", type=Path)
    parser.add_argument("--settings-db", type=Path)
    parser.add_argument("--clarification-only", action="store_true",
                        help="Save the original reply and draft without editing or confirming the goal or starting research.")
    args = parser.parse_args()
    run(CASES[args.case], args.output.resolve(), args.settings_db, clarification_only=args.clarification_only)
