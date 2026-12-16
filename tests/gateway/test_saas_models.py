import hashlib
import json

import pytest

from gateway import saas_models


def test_unmanaged_mode_does_not_override_models(monkeypatch):
    monkeypatch.delenv("HERMES_SAAS_MODEL_BRIDGE", raising=False)
    assert saas_models.options() is None
    assert saas_models.runtime("unmanaged", None) is None


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_managed_model_requires_local_session_and_honors_explicit_pick(tmp_path, monkeypatch, encoding):
    file = tmp_path / "saas-model.json"
    file.write_text(json.dumps({"port": 65000, "ticket": "test-only"}), encoding=encoding)
    monkeypatch.setenv("HERMES_SAAS_MODEL_BRIDGE", str(file))
    monkeypatch.setattr("hermes_constants.profile_name_for_home", lambda _: "default")
    models = ["deepseek-v4.1-flash", "qwen-plus"]
    monkeypatch.setattr(saas_models, "options", lambda *, task_key: {"model": models[0], "providers": [{"models": models}]})
    with pytest.raises(RuntimeError, match="workspace task"):
        saas_models.runtime("chat", None)
    tasks = tmp_path / "saas-tasks"
    tasks.mkdir()
    key = hashlib.sha256(b'["local","default","chat"]').hexdigest()
    (tasks / (key + ".json")).write_text("{}")
    model, config = saas_models.runtime("chat", None)
    assert model == models[0]
    assert config["base_url"] == f"http://127.0.0.1:65000/{key}"
    assert config["provider"] == "custom"
    assert saas_models.runtime("chat", "qwen-plus")[0] == "qwen-plus"
    assert saas_models.runtime("chat", "legacy-model")[0] == models[0]

def test_catalog_for_existing_chat_is_requested_by_task(monkeypatch):
    paths = []

    class Connection:
        status = 200

        def __init__(self, *args, **kwargs):
            pass

        def request(self, method, path, headers):
            paths.append((method, path))

        def getresponse(self):
            return self

        def read(self, size):
            return json.dumps({"models": ["allowed"], "default": "allowed", "labels": {"allowed": "平台名称"}}).encode()

        def close(self):
            pass

    monkeypatch.setattr(saas_models, "_bridge", lambda: (None, 1, "local"))
    monkeypatch.setattr(saas_models, "HTTPConnection", Connection)
    assert saas_models.options("old")["model"] == "allowed"
    current = saas_models.options(task_key="bound")
    assert current["providers"][0]["model_labels"] == {"allowed": "平台名称"}
    assert paths == [("GET", "/models"), ("GET", "/bound/models")]
