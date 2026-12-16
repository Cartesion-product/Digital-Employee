"""Only the local default gateway may pick up a committed enterprise assistant."""

import asyncio
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")
from fastapi import HTTPException


def test_desktop_notifies_owner_only_for_installed_enterprise_profiles(tmp_path, monkeypatch):
    from hermes_cli import gateway_multiplex_served
    from hermes_cli.web_routers.profiles import activate_installed_assistant

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    name = "saas-tenant-0123456789abcdef0123-0123456789abcdef0123"
    home = tmp_path / "profiles" / name
    home.mkdir(parents=True)
    state = SimpleNamespace()
    request = SimpleNamespace(state=state)
    called = []

    def notify(profile):
        called.append(profile)
        return ["default", profile] if len(called) > 1 else None

    monkeypatch.setattr(gateway_multiplex_served, "notify_multiplexer_profiles_changed", notify)

    def serve(target):
        return asyncio.run(activate_installed_assistant(target, request))

    for grant in (None, {"profile_id": str(home)}):
        state.native_http_principal = grant
        with pytest.raises(HTTPException) as exc:
            serve(name)
        assert exc.value.status_code == 403
    state.native_http_principal = {"profile_id": str(tmp_path)}
    for target in ("default", "personal", "../" + name, name):
        with pytest.raises(HTTPException) as exc:
            serve(target)
        assert exc.value.status_code == 404
    assert called == []
    (home / "saas-release.json").write_text("{}")
    assert serve(name) == {"ready": False}
    assert serve(name) == {"ready": True}
    assert called == [name, name]
