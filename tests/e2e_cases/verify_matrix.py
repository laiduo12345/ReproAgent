"""Deterministic full-workflow regression with scripted API decisions and real Docker."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shlex
from unittest.mock import patch

from packaging.utils import parse_wheel_filename

from reproagent.infrastructure.agent.adapters import AgentTurn, ToolCall
from reproagent.infrastructure.agent.openai_compatible import OpenAICompatibleModel
from scenarios import CASES, COMMAND, ROOT
from verify_live import run


# Only the deterministic transport knows these edits. Never load it in the live driver.
EDITS = {
    "pandas": ("pd.read_csv(path)", 'pd.read_csv(path, dtype={"id": "Int64"})', "id.dtype = Int64"),
    "encoding": ('encoding="utf-8"', 'encoding="gbk"', "北京"),
    "opencv": ("numpy==2.1.0", "numpy==1.26.4", "[[0, 29], [150, 76]]"),
    "config": ('return config.getint("sync", "retries", fallback=override or 3)',
               'return override if override is not None else config.getint("sync", "retries", fallback=3)',
               "retries=0"),
    "schema": ('.load(payload).data["quantity"]', '.load(payload)["quantity"]', "12"),
}
ORACLE = """
import json, subprocess, sys
result = subprocess.run([sys.executable, "-I", "-B", "reproduce.py"], capture_output=True, text=True)
checks = [dict(id="ok", passed=result.returncode == 0, expected="0", observed=str(result.returncode)),
          dict(id="output", passed=expected in result.stdout, expected=expected, observed=result.stdout or "empty")]
print(json.dumps(dict(assertions=checks)))
sys.exit(0 if all(row["passed"] for row in checks) else 1)
"""


def decisions(key):
    case = CASES[key]
    old, new, expected = EDITS[key]
    environment = dict(base_image=case.image, python_version=case.python, cpu_millicores=1000,
                       memory_bytes=1024**3, dependencies=case.pins, fixed_dependencies=case.fixed)
    scope = dict(writable_paths=[case.source], experiment=dict(sources=[]))
    plan = dict(
        candidates=[dict(candidate_id="fix", title="Correct the reported behavior",
                         steps=["Reproduce and edit the source"], derivation="Local input inspection")],
        environment_spec=environment, proposed_scope=scope, reproduction_steps=[COMMAND],
        oracle=dict(path="check.py", script=f"expected={expected!r}\n" + ORACLE,
                    acceptance_assertions=["ok"], regression_assertions=["output"]),
    )
    research = iter([
        ("inspect_environment", {}),
        ("validate_plan_environment", dict(environment_spec=environment, execution_scope=scope)),
        ("submit_plan", plan),
    ])
    prepare = iter([
        *(([("exec_cmd", dict(argv=["python", "-m", "pip", "install", *case.pins], timeout_ms=120000))])
          if case.pins else []),
        ("finish_environment", {"summary": "Prepared the supplied baseline."}),
    ])
    execute = iter([
        ("read_file", {"path": case.data}),
        ("read_file", {"path": case.source}),
        ("exec_cmd", {"argv": shlex.split(COMMAND)}),
        ("edit_file", dict(path=case.source, old_text=old, new_text=new)),
        *([("exec_cmd", {"argv": ["pip", "install", "-r", case.data], "timeout_ms": 120000})] if key == "opencv" else []),
        ("exec_cmd", {"argv": shlex.split(COMMAND)}),
        ("export_diff", {}),
        ("finish_attempt", {"summary": "Updated the approved source and reran the entrypoint."}),
    ])

    async def complete(self, messages, *, tools=(), tool_choice=None):
        names = {tool["function"]["name"] for tool in tools}
        if "submit_clarification" in names:
            name, args = "submit_clarification", {"reply": "请确认环境和目标。", "facts": []}
        elif "submit_plan" in names:
            name, args = next(research)
        elif "finish_environment" in names:
            name, args = next(prepare)
        elif "finish_attempt" in names:
            name, args = next(execute)
        elif not names and "Classify the observed sandbox result" in messages[0]["content"]:
            observation = json.loads(messages[0]["content"].splitlines()[-1])
            line = observation["untrusted_output_tail"]["stderr"].strip().splitlines()[-1]
            return AgentTurn(json.dumps(dict(decision="same", reason="Original failure", stream="stderr",
                                              excerpt=line)), total_tokens=100)
        else:
            raise AssertionError(names)
        if name not in names:
            raise AssertionError((name, names))
        return AgentTurn(None, (ToolCall(str(len(messages)), name, json.dumps(args)),), total_tokens=100)
    return complete


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--wheelhouse", type=Path, required=True)
    parser.add_argument("--cases", choices=CASES, nargs="+", default=list(CASES))
    args = parser.parse_args()
    os.environ.update(REPROAGENT_API_MODE="real", REPROAGENT_MODEL_BACKEND="openai-compatible",
                      REPROAGENT_MODEL_BASE_URL="http://127.0.0.1:1/v1", REPROAGENT_MODEL="fixture",
                      REPROAGENT_REQUEST_LIMIT="50", REPROAGENT_WHEELHOUSE=str(args.wheelhouse.resolve()))
    if "schema" in args.cases:
        lock = ROOT / CASES["schema"].folder / "wheels.lock"
        expected = dict(line.split(" --hash=sha256:") for line in lock.read_text().splitlines())
        actual = {}
        wheels = list(args.wheelhouse.glob("*.whl"))
        for wheel in wheels:
            name, version, *_ = parse_wheel_filename(wheel.name)
            actual[f"{name}=={version}"] = sha256(wheel.read_bytes()).hexdigest()
        if not expected.items() <= actual.items():
            raise ValueError("Include the exact wheels from the schema fixture lock.")
    for key in args.cases:
        with patch.object(OpenAICompatibleModel, "complete", decisions(key)):
            run(CASES[key], args.output / key, None, offline=True)
