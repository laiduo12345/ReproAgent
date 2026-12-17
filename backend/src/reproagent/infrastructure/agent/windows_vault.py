"""Optional WSL client for the current Windows user's credential manager.

The Windows interpreter runs this same module in isolated mode. Only the
ReproAgent service and generated credential references are accepted.
"""

import json
import os
from pathlib import Path
import re
import subprocess
import sys


class BridgeUnavailable(Exception):
    pass


class WindowsVault:
    def __init__(self, python: str):
        if not Path(python).is_absolute() or not Path(python).is_file():
            raise BridgeUnavailable()
        self.python = python

    def _request(self, operation, service, ref, secret=None):
        try:
            result = subprocess.run(
                [self.python, "-I", "-m", "reproagent.infrastructure.agent.windows_vault"],
                input=json.dumps([operation, service, ref, secret]).encode(),
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10, check=False,
            )
            if result.returncode == 0:
                response = json.loads(result.stdout)
                if response is None or isinstance(response, str):
                    return response
        except (OSError, ValueError, subprocess.TimeoutExpired):
            raise BridgeUnavailable() from None
        if result.returncode == 3:
            raise PermissionError()
        if result.returncode == 4:
            raise OSError()
        raise BridgeUnavailable()

    def set_password(self, service, ref, secret):
        self._request("set", service, ref, secret)

    def get_password(self, service, ref):
        return self._request("get", service, ref)

    def delete_password(self, service, ref):
        self._request("delete", service, ref)


def _serve():
    if os.name != "nt":
        return 2
    from keyring.backends.Windows import WinVaultKeyring

    operation, service, ref, secret = json.load(sys.stdin.buffer)
    if service != "ReproAgent" or not re.fullmatch(
        r"catalog-[a-f0-9]{32}|(?:research|execution)-[a-f0-9]{48}", ref
    ):
        return 2
    vault = WinVaultKeyring()
    value = None
    try:
        if operation == "get":
            value = vault.get_password(service, ref)
        elif operation == "set" and isinstance(secret, str) and secret:
            vault.set_password(service, ref, secret)
        elif operation == "delete":
            vault.delete_password(service, ref)
        else:
            return 2
    except Exception as error:
        return 3 if isinstance(error, PermissionError) or getattr(error, "winerror", None) == 5 else 4
    sys.stdout.buffer.write(json.dumps(value).encode())
    return 0


if __name__ == "__main__":
    sys.exit(_serve())
