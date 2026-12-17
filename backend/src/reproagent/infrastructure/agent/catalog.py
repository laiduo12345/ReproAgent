"""Shared model directory. Only opaque references to host credentials enter SQLite."""

from contextlib import closing
from os import getenv
from pathlib import Path
from sqlite3 import Connection
from time import time_ns
from typing import Annotated, Literal
from uuid import uuid4
import json

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from reproagent.domain.models import canonical_json_sha256
from reproagent.infrastructure.storage.database import connect

from . import settings
from .runtime import MODEL_ROLES, ModelConfiguration, ModelRole, RuntimeConfigurationError, model_configuration

Id = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,96}$")]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Id


class Credential(Entry):
    name: Name
    source: Literal["environment", "vault"] = "vault"
    version: int = 1


class Model(Entry):
    upstream: str = Field(max_length=256)
    alias: str = Field(default="", max_length=128)
    enabled: bool = True
    key_id: Id | None = None
    rate: int | None = Field(default=None, ge=0, le=10**9, strict=True)
    host_rate: bool = False


class Provider(Entry):
    name: Name
    kind: Literal["openai-compatible", "codex"]
    endpoint: str = Field(max_length=2048)
    enabled: bool = True
    keys: list[Credential] = Field(default_factory=list, max_length=100)
    default_key: Id | None = None
    models: list[Model] = Field(default_factory=list, max_length=1000)

    @model_validator(mode="after")
    def check_links(self):
        ids = {k.id for k in self.keys}
        if len(ids) != len(self.keys) or (self.default_key is not None and self.default_key not in ids):
            raise ValueError()
        if self.kind == "codex" and (self.endpoint or self.keys):
            raise ValueError()
        if any(m.key_id is not None and m.key_id not in ids for m in self.models):
            raise ValueError()
        if len({m.upstream for m in self.models}) != len(self.models):
            raise ValueError()
        return self


class Catalog(BaseModel):
    revision: int = 1
    providers: list[Provider] = Field(default_factory=list)
    defaults: dict[ModelRole, Id | None] = Field(default_factory=lambda: dict.fromkeys(MODEL_ROLES))

    def find(self, model_id: str | None):
        for provider in self.providers:
            for model in provider.models:
                if model.id == model_id:
                    return provider, model
        raise Unavailable()


class Unavailable(RuntimeConfigurationError):
    def __init__(self):
        super().__init__("模型尚未配置或已失效，请在模型配置中检查连接并重新选择。")


class Binding(BaseModel):
    model_id: str
    provider_id: str
    key_id: str | None
    fingerprint: str


class Directory:
    def __init__(self, catalog: Catalog, references: dict[str, str], *, stored: bool = True):
        self.catalog = catalog
        self.references = references
        self.stored = stored

    def import_role(self, role: ModelRole, saved: settings.RoleSettings, prefix: str):
        config = saved.config
        if config.kind != "codex" and not config.base_url:
            return
        keys = []
        key_id = None
        if saved.reference:
            key_id = prefix + "-key"
            env = saved.reference == "environment"
            self.references[key_id] = "env:" + role if env else saved.reference
            keys.append(Credential(id=key_id, name="环境变量" if env else "已保存的密钥",
                                   source="environment" if env else "vault", version=saved.revision))
        model = Model(id=prefix + "-model", upstream=config.model, host_rate=True)
        self.catalog.providers.append(Provider(
            id=prefix, name=("研究" if role == "research" else "执行") + " · 导入配置",
            kind=config.kind, endpoint=config.base_url, models=[model], keys=keys, default_key=key_id,
        ))
        self.catalog.defaults[role] = model.id

    @classmethod
    def load(cls, db: Connection):
        row = db.execute("SELECT value_json FROM settings WHERE key='model-catalog'").fetchone()
        if row:
            data = json.loads(row[0])
            return cls(Catalog.model_validate(data["catalog"]), data["references"])
        directory = cls(Catalog(), {}, stored=False)
        for role in MODEL_ROLES:
            saved = settings.legacy_role(db, role, allow_empty=True)
            directory.catalog.revision += saved.revision - 1
            directory.import_role(role, saved, "legacy-" + role)
        return directory

    @classmethod
    def read(cls, path: Path):
        with closing(connect(path)) as db:
            db.execute("BEGIN")
            return cls.load(db)

    def save(self, db: Connection):
        ids = [item.id for p in self.catalog.providers for item in [p, *p.models, *p.keys]]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate catalog identifier")
        if not self.stored:
            self._pin_legacy_tasks(db)
        self.catalog.revision += 1
        data = dict(catalog=self.catalog.model_dump(), references=self.references)
        db.execute("INSERT OR REPLACE INTO settings VALUES ('model-catalog',?,?)",
                   (json.dumps(data), time_ns() // 1_000_000))
        db.execute("DELETE FROM settings WHERE key IN ('model:research','model:execution')")

    @staticmethod
    def _pin_legacy_tasks(db):
        # Bind v1 tasks against the previous defaults before publishing the new directory.
        from .outbound import OutboundPolicy

        original = Directory.load(db)
        rows = db.execute("SELECT key,value_json FROM settings WHERE key LIKE 'outbound:%' "
                          "AND json_type(value_json,'$.bindings') IS NULL").fetchall()
        for key, raw in rows:
            grant = json.loads(raw)
            try:
                previous = OutboundPolicy.resolve(None, original, grant)
            except RuntimeConfigurationError:
                continue
            if previous.scope == grant["scope"]:
                grant.update(bindings=previous.snapshot(grant["at"])["bindings"], revision=1, catalog_scope=False)
                db.execute("UPDATE settings SET value_json=? WHERE key=?", (json.dumps(grant), key))

    def bind(self, role: ModelRole, model_id: str | None, *, pinned: Binding | None = None):
        provider, model = self.catalog.find(model_id)
        binding, _ = self.describe(role, provider, model, pinned=pinned)
        return binding

    @staticmethod
    def describe(role: ModelRole, provider: Provider, model: Model, *, pinned: Binding | None = None):
        """Resolve the public target without opening the credential store."""
        if not provider.enabled or not model.enabled:
            raise Unavailable()
        key = pinned.key_id if pinned else model.key_id or provider.default_key
        entry = next((k for k in provider.keys if k.id == key), None)
        if key and not entry:
            raise Unavailable()
        executable = settings.codex_executable(role) if provider.kind == "codex" else None
        config = ModelConfiguration(provider.kind, provider.endpoint, model.upstream, executable, None)
        digest = canonical_json_sha256([provider.id, model.id, config.public_scope, key, entry.version if entry else 0])
        binding = Binding(provider_id=provider.id, model_id=model.id, key_id=key, fingerprint=digest)
        if pinned and binding != pinned:
            raise Unavailable()
        return binding, config

    def settings(self, role: ModelRole, binding: Binding, *, secret: bool = False):
        self.bind(role, binding.model_id, pinned=binding)
        provider, model = self.catalog.find(binding.model_id)
        return self.connection(role, provider, model.upstream, binding.key_id, secret=secret)

    def connection(self, role, provider, upstream, key, *, secret=True):
        reference = self.references[key] if key else None
        api_key = None
        if reference and reference.startswith("env:"):
            if secret:
                try:
                    env = model_configuration(reference[4:])
                except RuntimeConfigurationError:
                    raise settings.CredentialUnavailable() from None
                if (env.kind, env.base_url) != (provider.kind, provider.endpoint):
                    raise settings.CredentialUnavailable()
                api_key = env.api_key
            reference = "environment"
        executable = settings.codex_executable(role) if provider.kind == "codex" else None
        config = ModelConfiguration(provider.kind, provider.endpoint, upstream, executable, api_key)
        return settings.RoleSettings(self.catalog.revision, config, reference)

    def billing(self, role, binding, revision):
        provider, model = self.catalog.find(binding.model_id)
        rate = getenv("REPROAGENT_MODEL_USD_MICROS_PER_1K_TOKENS", "") if model.host_rate else ""
        return dict(role=role, provider=provider.name, model=model.upstream or "宿主默认",
                    model_id=model.id, selection_revision=revision, host_rate=model.host_rate,
                    rate=int(rate) if rate.isdecimal() else model.rate)


def legacy_write(db, role, updated):
    directory = Directory.load(db)
    if updated.reference == "environment":
        provider, model = directory.catalog.find(directory.catalog.defaults[role])
        reference = directory.references[model.key_id or provider.default_key]
    else:
        reference = updated.reference
    prefix = uuid4().hex
    directory.import_role(role, updated, prefix)
    if reference:
        directory.references[prefix + "-key"] = reference
    directory.save(db)
