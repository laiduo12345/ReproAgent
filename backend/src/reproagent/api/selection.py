"""Task-scoped model choices. Selecting an advertised option authorizes its exact target."""

from contextlib import closing
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from reproagent.application.commands import perform, put
from reproagent.domain.models import canonical_json_sha256
from reproagent.infrastructure.agent.catalog import Binding, Directory, Id, Unavailable
from reproagent.infrastructure.agent.outbound import OutboundPolicy, grant_record
from reproagent.infrastructure.agent.runtime import MODEL_ROLES, ModelRole
from reproagent.infrastructure.storage.database import connect

from .model_settings import _SensitiveRoute, _conflict
from .tasks import Services

router = APIRouter(prefix="/api", route_class=_SensitiveRoute)


class Target(BaseModel):
    destination: str
    fingerprint: str
    scope: str | None


class Option(BaseModel):
    id: str
    provider: str
    name: str
    upstream: str
    targets: dict[ModelRole, Target]


class PastGrant(BaseModel):
    at: int
    notice: str


class Selection(BaseModel):
    revision: int
    selected: dict[ModelRole, str | None]
    valid: dict[ModelRole, bool]
    models: list[Option]
    history: list[PastGrant]
    offline: bool


class Switch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command_id: Id
    expected_selection_revision: int = Field(strict=True, ge=1)
    role: ModelRole
    model_id: Id


def _target(task_id, record, role, provider, model):
    binding, config = Directory.describe(role, provider, model)
    scope = None
    if record:
        scope = canonical_json_sha256([
            "select-model-v1", task_id, record["scope"], record.get("revision", 1), role,
            binding.fingerprint, record["limit"], OutboundPolicy.request_limit(),
        ])
    return Target(destination=config.destination, fingerprint=binding.fingerprint, scope=scope)


def _options(directory, task_id=None, record=None, *, offline=False):
    models = []
    for p in directory.catalog.providers:
        if not p.enabled:
            continue
        for m in p.models:
            if m.enabled:
                targets = {role: _target(task_id, record, role, p, m) for role in MODEL_ROLES}
                models.append(Option(id=m.id, provider=p.name, name=m.alias or m.upstream or "宿主默认",
                                     upstream=m.upstream, targets=targets))
    selected = directory.catalog.defaults.copy()
    valid = {}
    for role in MODEL_ROLES:
        frozen = (record or {}).get("bindings", {}).get(role)
        if frozen:
            selected[role] = frozen["model_id"]
        try:
            directory.bind(role, selected[role], pinned=Binding.model_validate(frozen) if frozen else None)
            valid[role] = (record or {}).get("pending") != role
        except Unavailable:
            valid[role] = False
    return Selection(revision=(record or {}).get("revision", 1), models=models, selected=selected,
                     valid=valid, history=(record or {}).get("history", []), offline=offline)


@router.get("/model-options")
def options(services: Services) -> Selection:
    return _options(Directory.read(services.tasks.path), offline=not services.outbound)


@router.get("/tasks/{id}/model-selection")
def selection(id: str, services: Services) -> Selection:
    services.tasks.get_task(id)
    with closing(connect(services.tasks.path)) as db:
        db.execute("BEGIN")
        record = grant_record(db, id)
        result = _options(Directory.load(db), id, record if services.outbound else None,
                          offline=not record or not services.outbound)
        if (record and services.outbound and all(result.valid.values())
                and record["scope"] != OutboundPolicy.lookup(services.tasks.path, id, db=db).scope):
            result.valid = dict.fromkeys(MODEL_ROLES, False)
        return result


@router.put("/tasks/{id}/model-selection")
def switch(id: str, body: Switch, services: Services,
           consent: Annotated[str | None, Header(alias="X-ReproAgent-Consent")] = None) -> Selection:
    def apply(db, task, now):
        directory = Directory.load(db)
        record = grant_record(db, id)
        denied = HTTPException(403, {"code": "outbound_denied", "message": "请重新打开模型列表，核对外发范围。"})
        if not record or not services.outbound:
            raise denied
        if record.get("revision", 1) != body.expected_selection_revision:
            raise _conflict()
        target = _target(id, record, body.role, *directory.catalog.find(body.model_id))
        if target.scope != consent or record["limit"] != OutboundPolicy.task_limit(record):
            raise denied
        other = "execution" if body.role == "research" else "research"
        try:
            if not record.get("bindings") and record["scope"] != OutboundPolicy.lookup(
                services.tasks.path, id, db=db,
            ).scope:
                raise Unavailable()
            policy = OutboundPolicy.resolve(services.tasks.path, directory, record, {body.role: body.model_id})
            snapshot = policy.snapshot(now)
        except Unavailable:
            # Both roles may be broken after a shared credential is revoked. Repair one at a time.
            binding = directory.bind(body.role, body.model_id)
            snapshot = dict(scope="pending-" + uuid4().hex, at=now, pending=other, catalog_scope=True,
                            bindings={body.role: binding.model_dump()},
                            notice=f"{body.role} · {target.destination}。请继续选择 {other} 模型，外发已暂停。")
        snapshot["revision"] = record.get("revision", 1) + 1
        history = record.pop("history", [])
        history.append(record)
        snapshot.update(limit=record["limit"], used=record["used"], history=history)
        if "initial_limit" in record:
            snapshot["initial_limit"] = record["initial_limit"]
        put(db, "outbound:" + id, snapshot, now)
        services.events.append(event_id=uuid4().hex, task_id=id, type="model.changed", timestamp=now,
                               payload={"role": body.role, "revision": snapshot["revision"]}, connection=db)
        return {"revision": snapshot["revision"]}

    perform(services.tasks.path, id, "model-selection", body, apply)
    return selection(id, services)
