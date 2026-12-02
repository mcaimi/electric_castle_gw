"""Symmetric encryption for upstream credentials stored in the database."""

from __future__ import annotations

import json
import os

from cryptography.fernet import Fernet, InvalidToken

from electric_castle_gw.config import Settings

SECRET_KEY_FILE = "secret.key"


def resolve_encryption_key(settings: Settings) -> str:
    """The configured key, or one generated once and persisted in ``data_dir``."""
    configured = settings.security.encryption_key.get_secret_value()
    if configured:
        return configured
    path = settings.data_dir / SECRET_KEY_FILE
    if path.is_file():
        return path.read_text().strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    key = Fernet.generate_key().decode()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(key + "\n")
    return key


class Cipher:
    def __init__(self, key: str) -> None:
        try:
            self._fernet = Fernet(key.encode())
        except ValueError as exc:
            raise ValueError("security.encryption_key is not a valid Fernet key") from exc

    @classmethod
    def from_settings(cls, settings: Settings) -> Cipher:
        return cls(resolve_encryption_key(settings))

    def encrypt(self, value: str | None) -> str | None:
        if value is None:
            return None
        return self._fernet.encrypt(value.encode()).decode()

    def decrypt(self, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            return self._fernet.decrypt(value.encode()).decode()
        except InvalidToken as exc:
            raise RuntimeError(
                "failed to decrypt a stored secret; is security.encryption_key correct?"
            ) from exc

    def encrypt_headers(self, headers: dict[str, str] | None) -> str | None:
        return self.encrypt(json.dumps(headers)) if headers else None

    def decrypt_headers(self, value: str | None) -> dict[str, str]:
        raw = self.decrypt(value)
        return dict(json.loads(raw)) if raw else {}
