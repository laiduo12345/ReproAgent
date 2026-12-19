"""Opt-in file vault for services running without a desktop keyring."""
import os
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from cryptography.fernet import Fernet


class ServerVault:
    def __init__(self, directory: str, key_file: str):
        self.root = Path(directory)
        self.key_file = Path(key_file)
        if (not self.root.is_absolute() or not self.key_file.is_absolute()
                or self.key_file.resolve().is_relative_to(self.root.resolve())):
            raise ValueError("Use separate absolute paths for the vault and its service key.")
        if not self.key_file.is_file():
            raise FileNotFoundError("Missing server vault key.")
        if os.name == "posix" and self.key_file.stat().st_mode & 0o077:
            raise PermissionError("The vault key must be private to the service user.")

    def _cipher(self) -> Fernet:
        return Fernet(self.key_file.read_bytes().strip())

    def _path(self, service: str, reference: str) -> Path:
        return self.root / sha256(f"{service}\0{reference}".encode()).hexdigest()

    def set_password(self, service: str, reference: str, password: str) -> None:
        path = self._path(service, reference)
        encrypted = self._cipher().encrypt(path.name.encode() + b":" + password.encode())
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=self.root, delete=False) as tmp:
            try:
                tmp.write(encrypted)
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp.close()
                os.replace(tmp.name, path)
            finally:
                tmp.close()
                Path(tmp.name).unlink(missing_ok=True)

    def get_password(self, service: str, reference: str) -> str | None:
        path = self._path(service, reference)
        if not path.exists():
            return None
        identity, _, value = self._cipher().decrypt(path.read_bytes()).partition(b":")
        if identity != path.name.encode():
            raise ValueError("Credential identity mismatch.")
        return value.decode()

    def delete_password(self, service: str, reference: str) -> None:
        self._path(service, reference).unlink(missing_ok=True)
