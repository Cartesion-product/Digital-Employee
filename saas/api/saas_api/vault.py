"""Authenticated encryption for model credentials and private call bodies."""

import base64
import os
from pathlib import Path
from secrets import token_bytes

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .database import database_url
from .errors import ApiError


def private_key(setting: str, filename: str) -> bytes:
    configured = os.environ.get(setting)
    try:
        if configured:
            key = base64.b64decode(configured, validate=True)
        elif database_url().host in {"localhost", "127.0.0.1", "::1"}:
            # Local development only. Keep the key outside the repo and the database.
            path = Path.home() / ".zeroth" / filename
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not path.exists():
                try:
                    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as file:
                        file.write(token_bytes(32))
                except FileExistsError:
                    pass
            key = path.read_bytes()
        else:
            raise ValueError
        if len(key) != 32:
            raise ValueError
        return key
    except (ValueError, OSError):
        raise ApiError(503, "vault_unavailable", f"请检查服务端 {setting} 密钥配置。") from None


def cipher() -> AESGCM:
    return AESGCM(private_key("SAAS_DATA_KEY", "saas-data.key"))


def seal(context: str, data: bytes) -> bytes:
    nonce = token_bytes(12)
    return nonce + cipher().encrypt(nonce, data, context.encode())


def unseal(context: str, data: bytes) -> bytes:
    try:
        return cipher().decrypt(data[:12], data[12:], context.encode())
    except (InvalidTag, ValueError):
        raise ApiError(503, "vault_unavailable", "数据解密失败，请检查原加密密钥。") from None
