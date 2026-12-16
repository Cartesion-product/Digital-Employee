"""Operator-owned settings for OpenAI-compatible chat endpoints."""

import ipaddress
import os
import re
import socket
import ssl
from http.client import HTTPConnection, HTTPSConnection
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, field_validator

from .errors import ApiError
from .vault import seal, unseal


def local_endpoint(url: str) -> bool:
    return url in os.environ.get("SAAS_MODEL_LOCAL_ORIGINS", "").split(",") and urlsplit(url).hostname == "127.0.0.1"


def endpoint(value: str) -> str:
    value = value.strip().rstrip("/").removesuffix("/chat/completions").rstrip("/")
    if not re.fullmatch(r"https?://[a-zA-Z0-9.-]+(:[0-9]{1,5})?(/[a-zA-Z0-9._~/-]*)?", value):
        raise ValueError
    parsed = urlsplit(value)
    if not parsed.hostname or parsed.port == 0 or ".." in parsed.path.split("/"):
        raise ValueError
    if local_endpoint(value) and parsed.scheme == "http":
        return value
    if parsed.scheme != "https" or "." not in parsed.hostname or parsed.hostname.endswith(".localhost"):
        raise ValueError
    try:
        ip = ipaddress.ip_address(parsed.hostname)
    except ValueError:
        return value
    if not ip.is_global or ip.is_multicast:
        raise ValueError
    return value


class PublicConnection(HTTPSConnection):
    """Connect to a validated address while retaining the configured TLS name."""

    def connect(self):
        addresses = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
        for _, _, _, _, address in addresses:
            ip = ipaddress.ip_address(address[0])
            if not ip.is_global or ip.is_multicast:
                raise OSError("Non-public address")
        for family, kind, proto, _, address in addresses:
            sock = socket.socket(family, kind, proto)
            try:
                sock.settimeout(self.timeout)
                sock.connect(address)
                self.sock = ssl.create_default_context().wrap_socket(sock, server_hostname=self.host)
                return
            except OSError:
                sock.close()
        raise OSError("Provider connection failed")


class Tuning(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    temperature: float | None = Field(default=None, ge=0, le=2)
    top_p: float | None = Field(default=None, ge=0, le=1)
    top_k: int | None = Field(default=None, ge=1, le=10000)
    max_tokens: int | None = Field(default=None, ge=1, le=10_000_000)
    presence_penalty: float | None = Field(default=None, ge=-2, le=2)
    frequency_penalty: float | None = Field(default=None, ge=-2, le=2)
    seed: int | None = Field(default=None, ge=0, le=2147483647)
    enable_thinking: bool | None = None
    reasoning_effort: Literal["low", "medium", "high"] | None = None
    include_usage: bool | None = None


class Configuration(BaseModel):
    label: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    provider: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    base_url: str = Field(max_length=512)
    upstream_model: Annotated[str, StringConstraints(
        strip_whitespace=True, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_./:@+-]{0,199}$"
    )]
    api_key: SecretStr = SecretStr("")
    timeout: int = Field(default=90, ge=1, le=180)
    tuning: Tuning = Field(default_factory=Tuning)

    @field_validator("base_url")
    @classmethod
    def validate_url(cls, value):
        return endpoint(value)

    @field_validator("api_key")
    @classmethod
    def validate_key(cls, value):
        if not re.fullmatch(r"[!-~]{0,4096}", value.get_secret_value()):
            raise ValueError
        return value


def origin(model) -> str:
    return model.base_url or os.environ.get("SAAS_MODEL_ORIGIN", "").rstrip("/")


def update_connection(model, body: Configuration):
    key = body.api_key.get_secret_value()
    if key:
        model.key_ciphertext = seal(f"key:{model.code}:{body.base_url}", key.encode())
        model.base_url = body.base_url
    elif body.base_url != origin(model) or not (model.key_ciphertext or os.getenv("SAAS_MODEL_KEY")):
        raise ApiError(422, "key_required", "新增模型或更换服务地址时，请填写对应的 API 密钥。")
    model.provider = body.provider
    model.upstream_model = body.upstream_model
    model.timeout = body.timeout
    model.parameters = body.tuning.model_dump(exclude_none=True)
    model.label = body.label


def resolve(model):
    try:
        url = endpoint(origin(model))
    except ValueError:
        raise ApiError(503, "models_disabled", "模型地址未配置或不可用。") from None
    if model.base_url:
        key = unseal(f"key:{model.code}:{url}", model.key_ciphertext).decode()
    else:
        key = os.getenv("SAAS_MODEL_KEY", "")
    if not re.fullmatch(r"[!-~]{1,4096}", key):
        raise ApiError(503, "models_disabled", "模型密钥未配置或格式不正确。")
    return url, key


def upstream(url: str, key: str, timeout: int, data: bytes):
    target = urlsplit(url)
    connection_type = HTTPConnection if local_endpoint(url) else PublicConnection
    connection = connection_type(target.hostname, target.port, timeout=timeout)
    try:
        connection.request("POST", target.path + "/chat/completions", data,
                           {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                            "Connection": "close"})
        return connection.getresponse()
    finally:
        # HTTPResponse holds its own buffered reader until the caller closes it.
        connection.close()
