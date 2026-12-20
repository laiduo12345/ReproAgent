"""Single-owner access. Neither plaintext passwords nor bearer tokens enter the database."""
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from secrets import token_bytes, token_hex, token_urlsafe
from time import time

from cryptography.exceptions import InvalidKey
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

from .database import connect


def digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def password_hash(password: str) -> str:
    if not 12 <= len(password) <= 256 or not password.strip():
        raise ValueError("密码长度应为 12 至 256 个字符。")
    return Argon2id(salt=token_bytes(16), length=32, iterations=3, lanes=1,
                    memory_cost=32768).derive_phc_encoded(password.encode())


def password_matches(password: str, encoded: str) -> bool:
    try:
        Argon2id.verify_phc_encoded(password.encode(), encoded)
    except (InvalidKey, ValueError):
        return False
    return True


@dataclass(frozen=True)
class Grant:
    token: str
    expires: int
    instance_id: str


class Access:
    def __init__(self, database: Path):
        self.database = database

    def configured(self) -> bool:
        with closing(connect(self.database)) as db:
            return db.execute("SELECT 1 FROM instance_access").fetchone() is not None

    def configure(self, password: str, *, reset: bool = False) -> None:
        encoded = password_hash(password)
        with closing(connect(self.database)) as db:
            db.execute("BEGIN IMMEDIATE")
            if reset:
                if not db.execute("UPDATE instance_access SET password_hash=?", (encoded,)).rowcount:
                    raise ValueError("请先初始化实例。")
            else:
                if db.execute("SELECT 1 FROM instance_access").fetchone():
                    raise ValueError("实例已有密码，重置请使用 reset。")
                db.execute("INSERT INTO instance_access VALUES (1,?,?)", (token_hex(16), encoded))
            db.execute("DELETE FROM client_sessions")
            db.execute("COMMIT")

    def login(self, password: str, origin: str, *, change_to: str | None = None,
              current: str | None = None) -> Grant | None:
        with closing(connect(self.database)) as db:
            identity, encoded = db.execute("SELECT instance_id,password_hash FROM instance_access").fetchone()
            if not password_matches(password, encoded):
                return None
            replacement = password_hash(change_to) if change_to is not None else None
            # Serialize issuance with password rotation, without holding a write lock during hashing.
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM instance_access WHERE password_hash=?", (encoded,)).fetchone():
                return None
            now = int(time())
            db.execute("DELETE FROM client_sessions WHERE expires<=?", (now,))
            if replacement:
                if not current or not db.execute(
                    "SELECT 1 FROM client_sessions WHERE digest=? AND origin=?", (digest(current), origin)
                ).fetchone():
                    return None
                db.execute("UPDATE instance_access SET password_hash=?", (replacement,))
                db.execute("DELETE FROM client_sessions")
            # A remembered device holds a revocable credential, never the instance password.
            expires = now + (8 * 3600 if origin.startswith("chrome-extension://") else 180 * 86400)
            token = token_urlsafe(32)
            db.execute("INSERT INTO client_sessions VALUES (?,?,?)", (digest(token), origin, expires))
            db.execute("COMMIT")
            return Grant(token, expires, identity)

    def lookup(self, token: str, origin: str) -> Grant | None:
        if not token or len(token) > 128:
            return None
        with closing(connect(self.database)) as db:
            row = db.execute(
                "SELECT expires,instance_id FROM client_sessions CROSS JOIN instance_access "
                "WHERE digest=? AND origin=? AND expires>?", (digest(token), origin, int(time()))
            ).fetchone()
        return Grant(token, *row) if row else None

    def revoke(self, token: str) -> None:
        with closing(connect(self.database)) as db:
            db.execute("DELETE FROM client_sessions WHERE digest=?", (digest(token),))
