"""Local model administration and one-shot host diagnostics."""

from contextlib import closing
from hashlib import sha256
from typing import Annotated, Literal
from uuid import uuid4
import asyncio
import json

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from reproagent.infrastructure.agent import settings
from reproagent.infrastructure.agent.catalog import Catalog, Directory, Id, Provider
from reproagent.infrastructure.agent.openai_compatible import ModelConnectionError, discover_models
from reproagent.infrastructure.agent.runtime import MODEL_ROLES, ModelRole
from reproagent.infrastructure.storage.database import connect

from .model_settings import ModelUpdate, _SensitiveRoute, _conflict, _invalid, diagnose
from .tasks import Services


router = APIRouter(prefix="/api/settings", route_class=_SensitiveRoute)


class Revision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=1, strict=True)


class ProviderUpdate(Revision):
    provider: Provider
    replacements: dict[Id, SecretStr] = Field(default_factory=dict, repr=False, json_schema_extra={"writeOnly": True})


class DefaultUpdate(Revision):
    research: Id
    execution: Id


class Probe(Revision):
    role: ModelRole = "research"
    model_id: Id | None = None


class ProbeResponse(BaseModel):
    result: Literal["connected", "auth_failed", "login_expired", "unreachable", "model_not_found", "provider_error"]
    models: list[str] = Field(default_factory=list)


class CatalogView(BaseModel):
    catalog: Catalog
    references: dict[str, list[str]]


def _view(db, directory):
    references = {}
    for task_id, raw in db.execute("""
        SELECT t.task_id,s.value_json FROM tasks t JOIN settings s ON s.key='outbound:' || t.task_id
        WHERE t.status NOT IN ('CANCELLED','COMPLETED','FAILED')
    """):
        for binding in json.loads(raw).get("bindings", {}).values():
            for key in ("model_id", "provider_id", "key_id"):
                if binding.get(key):
                    references.setdefault(binding[key], set()).add(task_id)
    return CatalogView(catalog=directory.catalog, references={k: sorted(v) for k, v in references.items()})


@router.get("/model-catalog")
def get_catalog(services: Services) -> CatalogView:
    with closing(connect(services.tasks.path)) as db:
        db.execute("BEGIN")
        return _view(db, Directory.load(db))


@router.get("/model-defaults")
def defaults(services: Services) -> dict[ModelRole, str | None]:
    return Directory.read(services.tasks.path).catalog.defaults


def _version(directory, expected):
    if directory.catalog.revision != expected:
        raise _conflict()


@router.put("/model-defaults")
def update_defaults(body: DefaultUpdate, services: Services) -> CatalogView:
    with closing(connect(services.tasks.path)) as db:
        db.execute("BEGIN IMMEDIATE")
        directory = Directory.load(db)
        _version(directory, body.expected_revision)
        for role in MODEL_ROLES:
            selected = getattr(body, role)
            directory.bind(role, selected)
            directory.catalog.defaults[role] = selected
        directory.save(db)
        view = _view(db, directory)
        db.execute("COMMIT")
        return view


def _validate(provider):
    if not provider.name.isprintable() or any(not k.name.isprintable() for k in provider.keys):
        raise _invalid()
    for model in provider.models:
        if not model.alias.isprintable() or model.upstream != model.upstream.strip():
            raise _invalid()
    # Apply the same strict URL/CLI and model rules as the legacy form, including for empty providers.
    for upstream in [m.upstream for m in provider.models] or ["ping"]:
        draft = ModelUpdate(provider=provider.kind, endpoint=provider.endpoint, model=upstream,
                            credential="clear", expected_revision=1)
        provider.endpoint = draft.endpoint


def _credentials(directory, old, provider, replacements, created):
    previous = {k.id: k for k in old.keys} if old else {}
    if not replacements.keys() <= {k.id for k in provider.keys}:
        raise _invalid()
    for key in provider.keys:
        saved = previous.get(key.id)
        if key.id in directory.references and not saved:
            raise _invalid()
        if key.id not in replacements:
            if not saved or (old.kind, old.endpoint) != (provider.kind, provider.endpoint):
                raise _invalid()
            key.version, key.source = saved.version, saved.source
            continue
        secret = replacements[key.id].get_secret_value()
        if not secret or len(secret) > 4096 or not secret.isascii() or not secret.isprintable() or " " in secret:
            raise _invalid()
        ref = "catalog-" + uuid4().hex
        try:
            settings._vault().set_password("ReproAgent", ref, secret)
        except Exception:
            raise settings.CredentialUnavailable() from None
        created.append(ref)
        directory.references[key.id] = ref
        key.source = "vault"
        key.version = max(directory.catalog.revision, saved.version if saved else 0) + 1


def _change(services, provider_id, revision, provider=None, replacements=None):
    created = []
    try:
        with closing(connect(services.tasks.path)) as db:
            db.execute("BEGIN IMMEDIATE")
            directory = Directory.load(db)
            _version(directory, revision)
            catalog = directory.catalog
            old = next((p for p in catalog.providers if p.id == provider_id), None)
            refs = set(directory.references.values())
            if not provider and not old:
                raise _invalid()
            if old:
                used = _view(db, directory).references
                removed = {m.id for m in old.models} - ({m.id for m in provider.models} if provider else set())
                if any(i in used or i in catalog.defaults.values() for i in removed):
                    raise HTTPException(409, {"code": "invalid_transition",
                                              "message": "模型仍被默认值或任务引用，可先停用，解除引用后再删除。"})
                for key in old.keys:
                    if not provider or all(k.id != key.id for k in provider.keys):
                        directory.references.pop(key.id, None)
            if provider:
                _validate(provider)
                _credentials(directory, old, provider, replacements, created)
                if old:
                    catalog.providers[catalog.providers.index(old)] = provider
                else:
                    catalog.providers.append(provider)
            else:
                catalog.providers.remove(old)
            directory.save(db)
            view = _view(db, directory)
            db.execute("COMMIT")
    except Exception as error:
        for ref in created:
            settings._remove(ref)
        if isinstance(error, ValueError) and not isinstance(error, settings.CredentialUnavailable):
            raise _invalid() from None
        raise
    for ref in refs - set(directory.references.values()):
        if not ref.startswith("env:"):
            settings._remove(ref)
    return view


@router.put("/providers/{provider_id}")
def save_provider(provider_id: Id, body: ProviderUpdate, services: Services) -> CatalogView:
    if provider_id != body.provider.id:
        raise _invalid()
    return _change(services, provider_id, body.expected_revision, body.provider, body.replacements)


@router.delete("/providers/{provider_id}")
def remove_provider(provider_id: Id, expected_revision: int, services: Services) -> CatalogView:
    return _change(services, provider_id, expected_revision)


@router.post("/providers/{provider_id}/{operation}")
async def probe(provider_id: Id, operation: Literal["test", "discover"], body: Probe, request: Request,
                services: Services, consent: Annotated[str | None, Header(alias="X-ReproAgent-Consent")] = None
                ) -> ProbeResponse:
    denied = HTTPException(403, {"code": "outbound_denied", "message": "离线模式或授权不允许此操作。"})
    if not services.outbound:
        raise denied
    directory = Directory.read(services.tasks.path)
    _version(directory, body.expected_revision)
    provider = next((p for p in directory.catalog.providers if p.id == provider_id and p.enabled), None)
    if not provider:
        raise _invalid()
    if operation == "test":
        binding = directory.bind(body.role, body.model_id)
        if binding.provider_id != provider_id:
            raise _invalid()
        config = directory.settings(body.role, binding, secret=True).resolved()
        action = "发送一次 ping，可能产生费用"
    else:
        if provider.kind == "codex" or body.model_id:
            raise _invalid()
        config = directory.connection(body.role, provider, "模型列表", provider.default_key).resolved()
        action = "读取一次模型列表"
    tokens = request.app.state.probes
    digest = sha256(json.dumps([operation, provider_id, body.model_dump(), config.public_scope,
                               config.api_key]).encode()).digest()
    if not consent:
        raise HTTPException(403, {"code": "outbound_consent_required", "scope": tokens.issue(digest),
                                  "message": f"向 {config.destination} 提交鉴权信息并{action}。不发送任务内容。"})
    if not tokens.consume(consent, digest):
        raise denied
    if operation == "test":
        return ProbeResponse(result=(await diagnose(body.role, config)).result)
    try:
        models = await asyncio.to_thread(discover_models, config.base_url, config.api_key)
    except ModelConnectionError as error:
        return ProbeResponse(result=error.reason)
    return ProbeResponse(result="connected", models=models)
