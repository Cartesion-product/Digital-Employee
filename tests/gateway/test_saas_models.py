import hashlib
import json

import pytest

from gateway import saas_models


def test_unmanaged_mode_does_not_override_models(monkeypatch):
    monkeypatch.delenv("HERMES_SAAS_MODEL_BRIDGE", raising=False)
    assert saas_models.options() is None
    assert saas_models.runtime("unmanaged", None) is None


def test_managed_model_requires_local_session_and_honors_explicit_pick(tmp_path, monkeypatch):
    file = tmp_path / "saas-model.json"
    file.write_text(json.dumps({"port": 65000, "ticket": "test-only"}))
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
