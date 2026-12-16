"""Opt-in local desktop bridge. The main process owns the account and task bindings."""

import hashlib
import json
import os
from http.client import HTTPConnection
from pathlib import Path


def _bridge():
    file = os.getenv("HERMES_SAAS_MODEL_BRIDGE")
    if not file:
        return None
    path = Path(file)
    info = json.loads(path.read_text(encoding="utf-8-sig"))
    return path.parent, int(info["port"]), info["ticket"]


def options(current=None, *, task_key=None):
    bridge = _bridge()
    if not bridge:
        return None
    _, port, ticket = bridge
    client = HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        path = f"/{task_key}/models" if task_key else "/models"
        client.request("GET", path, headers={"Authorization": "Bearer " + ticket})
        response = client.getresponse()
        if response.status != 200:
            raise RuntimeError("Zeroth AI model catalog unavailable")
        catalog = json.loads(response.read(2_000_000))
        models = catalog["models"]
    finally:
        client.close()
    return {
        "model": current if current in models else catalog["default"],
        "provider": "custom",
        "providers": [{"slug": "custom", "name": "Zeroth AI", "models": models,
                       "model_labels": catalog.get("labels", {}),
                       "is_current": True, "authenticated": True, "source": "saas"}],
    }


def runtime(session_id, model):
    bridge = _bridge()
    if not bridge:
        return None
    from hermes_constants import get_hermes_home, profile_name_for_home

    root, port, ticket = bridge
    profile = profile_name_for_home(get_hermes_home()) or "default"
    # A local chat may be bound to an explicit local route or to the ambient
    # connection. A remote machine with the same session id must never match.
    for connection in ("local", None):
        identity = json.dumps([connection, profile, session_id], ensure_ascii=False, separators=(",", ":"))
        key = hashlib.sha256(identity.encode()).hexdigest()
        if (root / "saas-tasks" / (key + ".json")).is_file():
            break
    else:
        raise RuntimeError("Open a new Zeroth AI chat to bind a workspace task")
    choices = options(task_key=key)
    if model not in choices["providers"][0]["models"]:
        model = choices["model"]
    if model not in choices["providers"][0]["models"]:
        raise RuntimeError("The default Zeroth AI model is unavailable")
    return model, {
        "provider": "custom", "requested_provider": "custom", "api_mode": "chat_completions",
        "api_key": ticket, "base_url": f"http://127.0.0.1:{port}/{key}",
    }
