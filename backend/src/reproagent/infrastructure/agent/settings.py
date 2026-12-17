"""Versioned host settings. SQLite holds references, never API keys."""

from contextlib import closing
from dataclasses import dataclass, replace
from os import getenv
from pathlib import Path
import json
import logging
import secrets
from sqlite3 import Connection
from time import time_ns

import keyring

from reproagent.infrastructure.storage.database import connect

from .runtime import ModelConfiguration, ModelRole, RuntimeConfigurationError, model_configuration


class CredentialUnavailable(RuntimeConfigurationError):
    def __init__(self):
        super().__init__("请检查宿主机系统凭据库及 API 和 Worker 的登录账户，或重新设置凭据。")


class StaleSettings(ValueError):
    pass


def _vault():
    # Reject plaintext/file fallback plugins on headless hosts.
    backend = keyring.get_keyring()
    if type(backend).__module__ == "keyring.backends.chainer":
        backend = backend.backends[0]
    if type(backend).__module__ not in {
        "keyring.backends.Windows", "keyring.backends.macOS", "keyring.backends.SecretService",
        "keyring.backends.kwallet",
    }:
        raise CredentialUnavailable()
    return backend


def _remove(reference: str | None) -> None:
    if reference and reference != "environment":
        try:
            _vault().delete_password("ReproAgent", reference)
        except Exception:
            logging.getLogger(__name__).warning("Could not remove an obsolete ReproAgent credential.")


def codex_executable(role: ModelRole) -> str | None:
    return getenv(f"REPROAGENT_{role.upper()}_CODEX_EXECUTABLE", getenv("REPROAGENT_CODEX_EXECUTABLE")) or None


@dataclass(frozen=True)
class RoleSettings:
    revision: int
    config: ModelConfiguration
    reference: str | None

    def resolved(self) -> ModelConfiguration:
        if not self.reference:
            return self.config
        try:
            key = (self.config.api_key if self.reference == "environment"
                   else _vault().get_password("ReproAgent", self.reference))
        except Exception:
            raise CredentialUnavailable() from None
        if not key:
            raise CredentialUnavailable()
        return replace(self.config, api_key=key)


def read_role(db: Connection | None, role: ModelRole, *, allow_empty: bool = False) -> RoleSettings:
    if db and db.execute("SELECT 1 FROM settings WHERE key='model-catalog'").fetchone():
        from .catalog import Directory, Unavailable
        directory = Directory.load(db)
        try:
            selected = directory.bind(role, directory.catalog.defaults[role])
            return directory.settings(role, selected, secret=True)
        except Unavailable:
            if not allow_empty:
                raise
            return RoleSettings(directory.catalog.revision, ModelConfiguration("openai-compatible", "", "", None, None), None)
    return legacy_role(db, role, allow_empty=allow_empty)


def legacy_role(db: Connection | None, role: ModelRole, *, allow_empty: bool = False) -> RoleSettings:
    row = db.execute("SELECT value_json FROM settings WHERE key = ?", ("model:" + role,)).fetchone() if db else None
    if not row:
        try:
            initial = model_configuration(role)
        except RuntimeConfigurationError:
            if not allow_empty:
                raise
            initial = ModelConfiguration("openai-compatible", "", "", None, None)
        return RoleSettings(1, initial, "environment" if initial.api_key else None)
    data = json.loads(row[0])
    kind, base, reference = data["provider"], data["endpoint"], data["reference"]
    key = None
    if reference == "environment":
        try:
            initial = model_configuration(role)
        except RuntimeConfigurationError:
            pass
        else:
            if initial.kind == kind and initial.base_url == base:
                key = initial.api_key
    executable = codex_executable(role) if kind == "codex" else None
    config = ModelConfiguration(kind, base, data["model"], executable, key)
    return RoleSettings(data["revision"], config, reference)


def runtime_roles(path: Path) -> tuple[RoleSettings, RoleSettings]:
    if not path.exists():
        return read_role(None, "research"), read_role(None, "execution")
    with closing(connect(path)) as db:
        db.execute("BEGIN")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'settings'").fetchone():
            return read_role(None, "research"), read_role(None, "execution")
        return read_role(db, "research"), read_role(db, "execution")


def save_role(path: Path, role: ModelRole, current: RoleSettings, config: ModelConfiguration,
              action: str) -> RoleSettings:
    reference = current.reference if action == "keep" else None
    if action == "replace":
        reference = role + "-" + secrets.token_hex(24)
        try:
            _vault().set_password("ReproAgent", reference, config.api_key)
        except Exception:
            raise CredentialUnavailable() from None
    updated = RoleSettings(current.revision + 1, config, reference)
    data = dict(revision=updated.revision, provider=config.kind, endpoint=config.base_url,
                model=config.model, reference=reference)
    try:
        with closing(connect(path)) as db:
            db.execute("BEGIN IMMEDIATE")
            if read_role(db, role, allow_empty=True).revision != current.revision:
                raise StaleSettings()
            if db.execute("SELECT 1 FROM settings WHERE key='model-catalog'").fetchone():
                from .catalog import legacy_write
                legacy_write(db, role, updated)
                db.execute("COMMIT")
                return updated
            db.execute("""
                INSERT INTO settings(key, value_json, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at
            """, ("model:" + role, json.dumps(data), time_ns() // 1_000_000))
            db.execute("COMMIT")
    except Exception:
        if action == "replace":
            _remove(reference)
        raise
    if reference != current.reference:
        _remove(current.reference)
    return updated
