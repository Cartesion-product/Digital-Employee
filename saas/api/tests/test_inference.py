import json
from io import BytesIO
from uuid import uuid4

from saas_api import inference
from test_auth import bearer, credentials, login


class Stream(BytesIO):
    status = 200

    def getheader(self, name, default=None):
        return "text/event-stream" if name == "Content-Type" else default


def test_catalog_and_bound_stream(auth_client, monkeypatch):
    client = auth_client
    assert client.get("/api/v1/models").status_code == 401
    client.post("/auth/register", json=credentials())
    headers = bearer(login(client)["access_token"])
    calls = []

    monkeypatch.setenv("SAAS_MODEL_ORIGIN", "https://service.example/v1")
    monkeypatch.setenv("SAAS_MODEL_KEY", "example-model-key")

    def send(url, key, timeout, data):
        calls.append(json.loads(data))
        return Stream(b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n')

    monkeypatch.setattr(inference, "upstream", send)
    result = client.get("/api/v1/models", headers=headers)
    assert result.json() == {
        "default": "deepseek-v4.1-flash", "models": ["deepseek-v4.1-flash", "qwen-flash", "qwen-plus"],
        "labels": {"deepseek-v4.1-flash": "DeepSeek V4.1 Flash", "qwen-flash": "Qwen Flash", "qwen-plus": "Qwen Plus"}
    }
    assert result.headers["cache-control"] == "no-store"
    task = client.post("/api/v1/tasks", headers=headers, json={
        "space": {"kind": "personal"}, "request_id": str(uuid4()),
    }).json()
    url = f"/api/v1/tasks/{task['task_id']}/chat/completions"
    body = {"model": "deepseek-v4.1-flash", "stream": True, "messages": [{"role": "user", "content": "ok"}]}
    assert client.post(url, json=body).status_code == 401
    assert client.post(url, headers=headers, json={**body, "model": "other"}).status_code == 422
    client.post("/auth/register", json=credentials("other@example.com"))
    other = client.post("/auth/login", json=credentials("other@example.com")).json()
    assert client.post(url, headers=bearer(other["access_token"]), json=body).status_code == 404
    assert calls == []
    response = client.post(url, headers=headers, json={**body, "base_url": "ignored", "api_key": "ignored"})
    assert response.status_code == 200
    assert response.content.endswith(b"data: [DONE]\n\n")
    assert calls[-1] == {**body, "enable_thinking": False, "max_tokens": 4096}
