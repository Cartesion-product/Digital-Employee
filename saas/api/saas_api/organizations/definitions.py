"""Publishable text and pinned reference schemas. No executable or secret fields."""

import re
from hashlib import sha256
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from ..errors import ApiError

Kind = Literal["skills", "connectors", "agents"]
Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
Tool = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,95}$")]
Refs = Annotated[list[UUID], Field(max_length=64)]


class Condition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)


class Definition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Short


class Skill(Definition):
    description: Text
    version: Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,47}$")]
    entry: Short
    manifest: list[Short] = Field(min_length=1, max_length=16)
    files: dict[str, str] = Field(max_length=16)
    dependencies: Refs = []
    changes: Text


class Connector(Definition):
    url: Annotated[str, StringConstraints(strip_whitespace=True, max_length=512)]
    authorization: Literal["employee", "proxy"]
    tools: list[Tool] = Field(min_length=1, max_length=64)


class ToolRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version_id: UUID
    tool: Tool


class Agent(Definition):
    role: Text
    steps: Text
    model_preference: Short | None = None
    skills: Refs = []
    tools: list[ToolRef] = Field(max_length=64, default_factory=list)
    departments: Refs = Field(min_length=1)


SCHEMAS = {"skills": Skill, "connectors": Connector, "agents": Agent}
FIELD_NAMES = {
    "name": "名称", "description": "说明", "version": "版本", "entry": "入口文件",
    "manifest": "文件清单", "files": "技能文件", "dependencies": "依赖", "changes": "变更说明",
    "url": "连接地址", "authorization": "授权方式", "tools": "工具", "role": "角色",
    "steps": "工作步骤", "model_preference": "默认模型", "skills": "技能", "departments": "部门",
}
SECRET = re.compile(
    r"(?i)(?:\b(?:sk|ghp|xox[baprs])[-_][a-z0-9._-]{6,}|-----BEGIN [\w ]*PRIVATE KEY|"
    r"\bBearer\s+\S+|(?:api[-_ ]?key|secret|token|password|passwd|authorization|access[-_ ]?key|密钥|密码)"
    r"""["']?\s*[:=：]\s*\S+|[a-z][a-z0-9+.-]*://[^/\s]*@|AKIA[A-Z0-9]{16})"""
)
FILENAME = re.compile(r"[\w-][\w .-]{0,90}\.(?:txt|md)", re.IGNORECASE)


def safe_text(value):
    if isinstance(value, dict):
        for key, item in value.items():
            safe_text(key)
            safe_text(item)
    elif isinstance(value, list):
        for item in value:
            safe_text(item)
    elif isinstance(value, str):
        if SECRET.search(value):
            raise ApiError(422, "secret_detected", "发现疑似密钥或凭据，请移除后重新提交。")
        if "\x00" in value:
            raise ApiError(422, "invalid_text", "请使用 UTF-8 纯文本。")


def manifest(skill: Skill):
    if skill.entry not in skill.files or not skill.files[skill.entry].strip():
        raise ApiError(422, "entry_missing", f"缺少入口文件或入口为空：{skill.entry}")
    diff = set(skill.manifest) ^ set(skill.files)
    if diff:
        raise ApiError(422, "manifest_mismatch", f"清单与文件不一致：{min(diff)[:100]}")
    if len(set(name.casefold() for name in skill.manifest)) != len(skill.manifest):
        raise ApiError(422, "duplicate_file", "清单中有重名文件。")
    result = []
    total = 0
    for name, content in sorted(skill.files.items()):
        if name.casefold() in {"memory.md", "user.md", "auth.json", ".env", "sessions.json", "cron.json"}:
            raise ApiError(422, "private_file", "请移除个人资料、记忆或运行时配置文件。")
        if (not FILENAME.fullmatch(name) or ".." in name
                or re.fullmatch(r"(?i)con|prn|aux|nul|com\d|lpt\d", name.split(".")[0])):
            raise ApiError(422, "invalid_file", f"只支持单层 .md 或 .txt 文件：{name[:100]}")
        data = content.encode()
        total += len(data)
        result.append({"path": name, "bytes": len(data), "sha256": sha256(data).hexdigest()})
    if total > 512 * 1024:
        raise ApiError(422, "skill_too_large", "文件总大小不能超过 512 KiB。")
    return result


def parse(kind: Kind, values: dict):
    safe_text(values)
    try:
        definition = SCHEMAS[kind].model_validate(values)
    except ValidationError as exc:
        location = exc.errors(include_input=False)[0]["loc"][0]
        label = FIELD_NAMES.get(location, "表单")
        raise ApiError(422, "invalid_definition", f"请检查{label}的内容和长度。") from None
    if isinstance(definition, Skill):
        manifest(definition)
    elif isinstance(definition, Connector):
        try:
            url = urlsplit(definition.url)
            valid = (
                url.hostname and url.port != 0 and not (url.username or url.password or url.query or url.fragment)
                and (url.scheme == "https" or (url.scheme == "http" and url.hostname == "127.0.0.1"))
                and re.fullmatch(r"https?://[a-zA-Z0-9.-]+(?::\d+)?(?:/[\w./-]*)?", definition.url, re.ASCII)
            )
        except ValueError:
            valid = False
        if not valid:
            raise ApiError(422, "invalid_endpoint", "请使用不含凭据、参数或片段的 HTTPS 地址。")
        if len(set(definition.tools)) != len(definition.tools):
            raise ApiError(422, "duplicate_tool", "允许工具中有重复项。")
    return definition
