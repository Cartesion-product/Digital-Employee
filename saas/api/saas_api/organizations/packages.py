"""Detached Ed25519 manifests and bounded, text-only ZIP payloads."""

import base64
import json
import os
from hashlib import sha256
from io import BytesIO
from uuid import UUID
from zipfile import BadZipFile, ZipFile, ZipInfo

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from ..errors import ApiError
from ..vault import private_key
from .definitions import safe_text


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def signing_key():
    return Ed25519PrivateKey.from_private_bytes(private_key("SAAS_RELEASE_KEY", "saas-release.key"))


def key_id(public):
    return sha256(public.public_bytes_raw()).hexdigest()


def trusted_keys():
    current = signing_key().public_key()
    keys = {key_id(current): current}
    try:
        for encoded in os.environ.get("SAAS_RELEASE_PUBLIC_KEYS", "").split():
            old = Ed25519PublicKey.from_public_bytes(base64.b64decode(encoded, validate=True))
            keys[key_id(old)] = old
    except ValueError:
        raise ApiError(503, "invalid_release_keys", "请检查发布验签公钥配置。") from None
    return keys


def descriptor(path, data):
    return {"path": path, "bytes": len(data), "sha256": sha256(data).hexdigest()}


def contents(skill_files, preview):
    agent = preview["template"]
    files = {"SOUL.md": agent["role"].encode(), "TASKS.md": agent["steps"].encode()}
    skills = []
    for ref in preview["skills"]:
        skill = skill_files[ref["version_id"]]
        directory = f'skills/{ref["id"]}/'
        for name, text in skill.files.items():
            files[directory + name] = text.encode()
        skills.append({
            "id": str(ref["id"]), "version_id": str(ref["version_id"]), "version": skill.version, "name": skill.name,
            "entry": directory + skill.entry, "dependencies": list(map(str, skill.dependencies)),
        })
    connectors = [{
        "id": str(ref["id"]), "version_id": str(ref["version_id"]), "version": ref["version"],
        "name": ref["name"], "authorization": ref["authorization"], "url": ref["url"], "tools": ref["tools"],
    } for ref in preview["connectors"]]
    return files, skills, connectors


def build(skill_files, preview, tenant_id: UUID, release_id: UUID, version: int, changes: str):
    files, skills, connectors = contents(skill_files, preview)
    agent = preview["template"]
    safe_text(changes)
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        for path, data in sorted(files.items()):
            archive.writestr(ZipInfo(path), data)
    payload = buffer.getvalue()
    key = signing_key()
    manifest = {
        "schema_version": 1, "min_client_version": "0.0.0", "tenant_id": str(tenant_id),
        "release_id": str(release_id), "template_id": str(preview["id"]), "revision": preview["revision"],
        "draft_id": str(preview["version_id"]), "name": agent["name"], "version": version, "changes": changes,
        "department_ids": sorted(set(agent["departments"])), "model_preference": agent["model_preference"],
        "skills": skills, "connectors": connectors,
        "files": [descriptor(path, data) for path, data in sorted(files.items())],
        "bytes": len(payload), "sha256": sha256(payload).hexdigest(), "key_id": key_id(key.public_key()),
        "algorithm": "Ed25519",
    }
    manifest["signature"] = base64.b64encode(key.sign(canonical(manifest))).decode()
    verify(manifest, payload, trusted_keys())
    return manifest, payload


def verify(manifest, payload, keys):
    """Check the detached signature before opening an archive. Never extract paths on the server."""
    try:
        signed = manifest.copy()
        signature = base64.b64decode(signed.pop("signature"), validate=True)
        keys[signed["key_id"]].verify(signature, canonical(signed))
        if signed["schema_version"] != 1 or signed["algorithm"] != "Ed25519":
            raise ValueError
        if payload is None:
            return
        if len(payload) != signed["bytes"] or sha256(payload).hexdigest() != signed["sha256"]:
            raise ValueError
        with ZipFile(BytesIO(payload)) as archive:
            actual = [descriptor(path, archive.read(path)) for path in archive.namelist()]
            if actual != signed["files"]:
                raise ValueError
    except (BadZipFile, KeyError, ValueError, TypeError, InvalidSignature):
        raise ApiError(503, "release_integrity", "发布内容校验失败，请联系企业管理员。") from None
