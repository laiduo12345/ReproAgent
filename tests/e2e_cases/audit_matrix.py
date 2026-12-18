"""Recheck model or scripted runs in fresh offline containers, without exposing private tests."""

import argparse
import asyncio
from contextlib import closing
from hashlib import sha256
from importlib.resources import files
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from reproagent.domain.models import EnvironmentSpec, ExecutionScope
from reproagent.infrastructure.sandbox.provider import DockerSandboxProvider
from scenarios import CASES, ROOT
from verify_live import review


CHECKS = {
    "config": """
f = module['retries']
p = Path('settings.ini')
assert [f(p, 0), f(p, 7), f(p), f(Path('missing.ini'))] == [0, 7, 6, 3]
p = Path('/tmp/extra.ini')
p.write_text('[sync]\\nretries=0\\n')
assert f(p) == 0 and f(p, 10) == 10
""",
    "schema": """
from marshmallow import ValidationError
from importlib.metadata import version
assert version('marshmallow') == '3.26.1'
f = module['quantity']
for n in [0, 7, 987654]:
    value = f({'quantity':str(n)})
    assert type(value) is int and value == n
for payload in ({}, {'quantity':'bad'}, {'quantity':None}):
    try:
        f(payload)
    except ValidationError:
        continue
    raise AssertionError(payload)
""",
    "pandas": """
import pandas as pd
assert pd.__version__ == '2.2.3'
f = module['load_csv']
p = Path('/tmp/extra.csv')
p.write_text('id,name\\n9007199254740993,x\\n,y\\n-1,z\\n')
for path in [p, Path('sample.csv')]:
    frame = f(path)
    expected = pd.read_csv(path, dtype={'id':'Int64'})
    pd.testing.assert_frame_equal(frame, expected)
""",
    "encoding": """
f = module['read_sales']
p = Path('/tmp/extra.csv')
p.write_text('city,amount\\n重庆,90\\n西安,-16\\n',encoding='gbk')
assert f(p) == [('重庆',90), ('西安',-16)]
assert f(Path('cities.csv')) == [('北京',12), ('上海',7)]
""",
    "opencv": """
from importlib.metadata import version
assert version('opencv-python-headless') == '4.9.0.80'
assert module['gray'].tolist() == [[0,29],[150,76]]
""",
}


async def independent(key, root, manifest):
    case = CASES[key]
    spec = EnvironmentSpec.model_validate(dict(manifest["environment_spec"],
                                               base_image="sha256:" + manifest["image_digest"]))
    if manifest["schema_version"] == 2:
        selection = manifest["candidate_lock"]
        pins = tuple(p["name"] + "==" + p["version"] for p in selection["files"] if p["filename"].endswith(".whl"))
        spec = spec.model_copy(update={"dependencies": pins})
        (root / "wheels").mkdir()
        for item in selection["files"]:
            name = item["filename"]
            (root / "wheels" / name).write_bytes((root / "packages" / name).read_bytes())
    source = ROOT / case.folder
    files = ("reproduce.py", case.data)
    async with DockerSandboxProvider(wheelhouse=root / "wheels") as provider:
        sid = await provider.create(spec, ExecutionScope(writable_paths=files), ttl_ms=120000)
        for path in files:
            await provider.write_file(sid, path, (source / path).read_bytes())
        snapshot = await provider.snapshot(sid)
        await provider.destroy(sid)
        scope = ExecutionScope(writable_paths=(case.source,))
        sid = await provider.clone(snapshot, scope, ttl_ms=120000)
        await provider.apply_patch(sid, (root / "changes.patch").read_bytes())
        if not await provider.export_diff(sid):
            raise ValueError("Missing independent diff")
        test = ("import runpy, os\nfrom pathlib import Path\nos.environ['OPENBLAS_NUM_THREADS']='1'\n"
                "module=runpy.run_path('reproduce.py')\n" + CHECKS[key])
        result = await provider.exec_cmd(sid, ("python", "-I", "-B", "-c", test), timeout_ms=30000)
        if result.exit_code or result.truncated:
            raise ValueError(f"Business validation failed: {result.stderr!r}")
        for path in set(files) - {case.source}:
            if await provider.read_file(sid, path, start=0, stop=65536) != (source / path).read_bytes():
                raise ValueError("Unexpected input change")


def audit(key, output):
    def read(name):
        return json.loads((output / (name + ".json")).read_bytes())

    with closing(sqlite3.connect((output / "tasks.sqlite3").resolve().as_uri() + "?mode=ro", uri=True)) as db:
        calls, models = {}, []
        for role, model, reported, basis, count, tokens in db.execute("""
            SELECT json_extract(s.value_json, '$.role'), json_extract(s.value_json, '$.model'),
                   json_extract(s.value_json, '$.reported_model'), b.estimate_basis, count(*),
                   sum(json_extract(b.usage_json,'$.tokens'))
              FROM budget_ledger b JOIN settings s ON s.key='model-charge:' || b.reservation_id
             WHERE category='model' AND settled_at IS NOT NULL GROUP BY 1,2,3,4"""):
            models.append(dict(role=role, requested=model, reported=reported, estimate_basis=basis,
                               calls=count, tokens=tokens))
            calls[role] = calls.get(role, 0) + count
        if set(calls) != {"research", "execution"} or db.execute(
            "SELECT 1 FROM budget_ledger WHERE settled_at IS NULL"
        ).fetchone():
            raise ValueError("Incomplete billing")
        tools = {"research": [], "execution": []}
        for kind, data in db.execute("SELECT type,payload_json FROM events ORDER BY seq"):
            event = json.loads(data)
            if kind == "research.progress" and event.get("kind") == "tool" and event["outcome"] == "completed":
                tools["research"].append(event["tool"])
            if kind == "log" and event["message"].startswith("execution ") and event["message"].endswith(" completed"):
                tools["execution"].append(event["message"].split()[1])
        if not (tools["research"] and {"edit_file", "apply_patch", "write_file"}.intersection(tools["execution"])):
            raise ValueError("Incomplete tool audit")

    goal = read("goal")
    ref = dict(object_id=goal["goal_id"], version=goal["version"], content_hash=goal["content_hash"])
    offline = all(item["requested"] == "fixture" for item in models)
    for path in output.glob("plan-*.json"):
        plan = read(path.stem)
        review(CASES[key], plan, ref, offline)
        if not (output / path.name.replace("plan-", "confirmed-")).is_file():
            raise ValueError("Missing plan confirmation")

    with TemporaryDirectory() as temp:
        root = Path(temp)
        with ZipFile(output / "reproduction.zip") as archive:
            archive.extractall(root)
        manifest = json.loads((root / "run-manifest.json").read_bytes())
        if (not manifest["patch"] or not manifest.get("baseline_lock") or not manifest.get("candidate_lock") or manifest["image_archive_sha256"]
                or (root / "image.tar").exists()):
            raise ValueError("Invalid archive contents")
        if (root / "replay.py").read_bytes() != files("reproagent.application.verification").joinpath("replay.py").read_bytes():
            raise ValueError("Unexpected host replay script")
        result = subprocess.run([sys.executable, "-I", "replay.py"], cwd=root, check=True,
                                stdout=subprocess.PIPE, timeout=300)
        replay = json.loads(result.stdout)
        if replay["verdict"] != "VERIFIED_CONDITIONAL" or replay["baseline_reproduction"]["status"] != "PASSED":
            raise ValueError("Expected independent baseline and verified repair")
        asyncio.run(independent(key, root, manifest))
        details = dict(case=key, models=models, calls=calls, tools=tools, budget=read("budget")["used"],
                       outbound=read("consent")["used"], task=goal["task_id"], replay=replay,
                       patch=sha256((root / "changes.patch").read_bytes()).hexdigest(),
                       image=manifest["image_digest"], lock=manifest["candidate_lock"], baseline=manifest["baseline_lock"],
                       wheels=manifest["package_sha256"], business="PASSED")
        (output / "audit.json").write_text(json.dumps(details, ensure_ascii=False, indent=2), encoding="utf-8")
        print(key, calls, details["budget"], "PASS", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=CASES)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    audit(args.case, args.output)
