"""Project installed enterprise connectors into the current profile's MCP runtime."""

import hashlib
import json
import os
import re
from pathlib import Path

from hermes_constants import get_hermes_home, is_saas_enterprise_home


def _uuid(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", value)


def managed_servers():
    """M11+ receipts already describe the tool subset. Never persist credentials in config.yaml."""
    if not os.getenv("HERMES_SAAS_MODEL_BRIDGE"):
        return {}
    home = get_hermes_home()
    if not is_saas_enterprise_home(home) or home.is_symlink():
        return {}
    try:
        receipt = json.loads((home / "saas-release.json").read_text(encoding="utf-8"))
        release = receipt["release_id"]
        manifest = receipt["manifest"]
        if (receipt["profile"] != home.name or not _uuid(release) or manifest["release_id"] != release
                or receipt["connection_id"] != "local"):
            return {}
        servers = {}
        for item in manifest["connectors"]:
            connector = item["id"]
            tools = item["tools"]
            if not _uuid(connector) or not isinstance(tools, list) or not tools or not all(
                isinstance(name, str) and re.fullmatch(r"[\w.-]{1,96}", name, re.ASCII) for name in tools
            ):
                continue
            route = f"/mcp/{home.name}/{release}/{connector}"
            name = "zeroth_" + hashlib.sha256(route.encode()).hexdigest()[:12]
            servers[name] = {
                "url": "http://127.0.0.1:1" + route,
                "tools": {"include": tools},
                "required": False,
            }
        return servers
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return {}


def managed_endpoint(name, config):
    """Re-read the current port on reconnect. Bind the ticket strictly to a derived local route."""
    if not name.startswith("zeroth_"):
        return None
    server = managed_servers().get(name)
    if not server or server["url"] != config["url"]:
        return None
    from agent.redact import register_vault_redaction_value

    info = json.loads(Path(os.environ["HERMES_SAAS_MODEL_BRIDGE"]).read_text(encoding="utf-8-sig"))
    port, ticket = info["port"], info["mcpTicket"]
    if not isinstance(port, int) or not 1 <= port <= 65535 or not re.fullmatch(r"[a-f0-9]{64}", ticket):
        raise ValueError("Desktop MCP bridge unavailable")
    register_vault_redaction_value(ticket)
    route = server["url"].removeprefix("http://127.0.0.1:1")
    return f"http://127.0.0.1:{port}{route}", {"Authorization": "Bearer " + ticket}
