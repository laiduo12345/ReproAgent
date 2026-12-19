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
from typing import Literal

import keyring
from .server_vault import ServerVault
from keyring.errors import InitError, KeyringLocked, NoKeyringError

from reproagent.domain.ports import RunnerError
from reproagent.infrastructure.storage.database import connect

from .runtime import ModelConfiguration, ModelRole, RuntimeConfigurationError, model_configuration
from .windows_vault import BridgeUnavailable, WindowsVault

CredentialCode = Literal[
    "credential_unavailable",
    "credential_bridge_unavailable",
    "credential_store_locked",
    "credential_access_denied",
    "credential_write_failed",
    "credential_read_failed",
    "credential_missing",
    "credential_env_invalid",
    "credential_env_mismatch",
    "credential_env_missing",
]
_MESSAGES: dict[CredentialCode, str] = {
    "credential_unavailable": "当前系统没有可用的安全凭据库。Linux 可启用 Secret Service 或 KWallet，WSL 也可配置 Windows 凭据管理器。",
    "credential_bridge_unavailable": "WSL 无法连接 Windows 凭据管理器。请检查 Windows Python 路径、WSL 互操作和当前登录会话。",
    "credential_store_locked": "系统凭据库已锁定。请在运行服务的账户下解锁后重试。",
    "credential_access_denied": "系统拒绝访问凭据库。请核对运行服务的账户是否有读写权限。",
    "credential_write_failed": "API Key 写入系统凭据库失败。请检查凭据库的写入权限和密钥长度，重新输入后保存。",
    "credential_read_failed": "无法从系统凭据库读取 API Key。请检查凭据服务是否运行，恢复后重试。",
    "credential_missing": "系统凭据库中找不到已保存的 API Key。请核对运行账户，或在供应商设置中重新输入密钥。",
    "credential_env_invalid": "无法加载原有的环境变量配置。请核对 MODEL_BACKEND、MODEL_BASE_URL 和 MODEL，重启 API 与 Worker。",
    "credential_env_mismatch": "环境变量中的服务或地址与保存的供应商不一致。已阻止发送密钥，请恢复原地址或改用新密钥。",
    "credential_env_missing": "环境变量中缺少 API Key。请为原角色配置 REPROAGENT_MODEL_API_KEY 或对应的角色密钥，并重启 API 与 Worker。",
}


class CredentialUnavailable(RunnerError):
    """Only fixed, safe messages may cross the API or Worker boundary."""

    def __init__(self, code: CredentialCode):
        self.code = code
        super().__init__(_MESSAGES[code])


class StaleSettings(ValueError):
    pass


_STORES = {
    "keyring.backends.Windows": "Windows 凭据管理器",
    "keyring.backends.macOS": "macOS 钥匙串",
    "keyring.backends.SecretService": "Secret Service",
    "keyring.backends.kwallet": "KWallet",
}


def _vault():
    directory = getenv("REPROAGENT_VAULT_DIR")
    key_file = getenv("REPROAGENT_VAULT_KEY_FILE")
    if directory or key_file:
        if not (directory and key_file):
            raise CredentialUnavailable("credential_unavailable")
        return ServerVault(directory, key_file)
    interpreter = getenv("REPROAGENT_WINDOWS_VAULT_PYTHON")
    if interpreter:
        return WindowsVault(interpreter)
    backend = keyring.get_keyring()
    if type(backend).__module__ == "keyring.backends.chainer":
        backend = next((b for b in backend.backends if type(b).__module__ in _STORES), None)
    if type(backend).__module__ not in _STORES:
        raise CredentialUnavailable("credential_unavailable")
    return backend


def _failure(error: Exception, fallback: CredentialCode) -> CredentialUnavailable:
    if isinstance(error, CredentialUnavailable):
        return error
    if isinstance(error, BridgeUnavailable):
        return CredentialUnavailable("credential_bridge_unavailable")
    if isinstance(error, (NoKeyringError, InitError)):
        return CredentialUnavailable("credential_unavailable")
    if isinstance(error, KeyringLocked):
        return CredentialUnavailable("credential_store_locked")
    if isinstance(error, PermissionError) or getattr(error, "winerror", None) == 5:
        return CredentialUnavailable("credential_access_denied")
    return CredentialUnavailable(fallback)


def vault_label() -> str:
    # Detection only. Listing providers must never fetch, write or unlock a key.
    try:
        backend = _vault()
    except Exception as error:
        raise _failure(error, "credential_unavailable") from None
    if isinstance(backend, ServerVault):
        return "服务器加密凭据库"
    if isinstance(backend, WindowsVault):
        return "Windows 凭据管理器（WSL）"
    return _STORES.get(type(backend).__module__, "系统凭据库")


def store_key(reference: str, key: str) -> None:
    try:
        _vault().set_password("ReproAgent", reference, key)
    except Exception as error:
        raise _failure(error, "credential_write_failed") from None


def _remove(reference: str | None) -> None:
    if reference and reference != "environment":
        try:
            _vault().delete_password("ReproAgent", reference)
        except Exception:
            logging.getLogger(__name__).warning("Could not remove an obsolete ReproAgent credential.")


@dataclass(frozen=True)
class RoleSettings:
    revision: int
    config: ModelConfiguration
    reference: str | None
    environment_role: ModelRole | None = None

    def resolved(self) -> ModelConfiguration:
        if self.reference is None:
            return self.config
        if not self.reference:
            raise CredentialUnavailable("credential_missing")
        if self.reference == "environment":
            try:
                env = model_configuration(self.environment_role)
            except RuntimeConfigurationError:
                raise CredentialUnavailable("credential_env_invalid") from None
            if (env.kind, env.base_url) != (self.config.kind, self.config.base_url):
                raise CredentialUnavailable("credential_env_mismatch")
            if not env.api_key:
                raise CredentialUnavailable("credential_env_missing")
            return replace(self.config, api_key=env.api_key)
        try:
            key = _vault().get_password("ReproAgent", self.reference)
        except Exception as error:
            raise _failure(error, "credential_read_failed") from None
        if not key:
            raise CredentialUnavailable("credential_missing")
        return replace(self.config, api_key=key)


def read_role(db: Connection | None, role: ModelRole, *, allow_empty: bool = False) -> RoleSettings:
    if db and db.execute("SELECT 1 FROM settings WHERE key='model-catalog'").fetchone():
        from .catalog import Directory, Unavailable
        directory = Directory.load(db)
        try:
            selected = directory.bind(role, directory.catalog.defaults[role])
            return directory.settings(role, selected)
        except Unavailable:
            if not allow_empty:
                raise
            return RoleSettings(directory.catalog.revision, ModelConfiguration("openai-compatible", "", "", None), None)
    return legacy_role(db, role, allow_empty=allow_empty)


def legacy_role(db: Connection | None, role: ModelRole, *, allow_empty: bool = False) -> RoleSettings:
    row = db.execute("SELECT value_json FROM settings WHERE key = ?", ("model:" + role,)).fetchone() if db else None
    if not row:
        try:
            initial = model_configuration(role)
        except RuntimeConfigurationError:
            if not allow_empty:
                raise
            initial = ModelConfiguration("openai-compatible", "", "", None)
        return RoleSettings(1, initial, "environment" if initial.api_key else None, role)
    data = json.loads(row[0])
    kind, base, reference = data["provider"], data["endpoint"], data["reference"]
    if kind != "openai-compatible":
        if not allow_empty:
            raise RuntimeConfigurationError("请重新配置该角色的模型服务。")
        return RoleSettings(data["revision"], ModelConfiguration("openai-compatible", "", "", None), None, role)
    config = ModelConfiguration(kind, base, data["model"], None)
    return RoleSettings(data["revision"], config, reference, role)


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
        store_key(reference, config.api_key)
    updated = RoleSettings(current.revision + 1, config, reference, current.environment_role)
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
