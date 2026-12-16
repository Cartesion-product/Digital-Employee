"""Browser routes for administrators and a separate employee-facing catalog."""

from html import escape
from secrets import token_urlsafe
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from ..auth.browser import BROWSER_COOKIE, HEADERS, SESSION_COOKIE, browser_cookie, posted
from ..errors import ApiError
from .console import group, layout, nav_item, shell
from .release_routes import archive_response
from .release_views import admin_detail, department_catalog, employee_detail, ledger
from .releases import Catalog, Publish, active, history, live_resources, managed, publish, withdraw
from .resource_portal import problem
from .resources import Library


def heading(row):
    return f'{row.manifest["name"]} · v{row.version}'


def release_portal(auth):
    router = APIRouter(include_in_schema=False)

    def actor(request):
        return auth.account(request.cookies.get(SESSION_COOKIE, ""), client="web")

    @router.get("/enterprise/{tenant_id}/releases")
    @router.get("/enterprise/{tenant_id}/releases/{release_id}")
    def show(request: Request, tenant_id: UUID, release_id: UUID | None = None, template_id: UUID | None = None,
             department_id: UUID | None = None, cursor: UUID | None = None):
        try:
            user = actor(request)
            csrf = request.cookies.get(BROWSER_COOKIE) or token_urlsafe(32)
            with auth.sessions() as db:
                library = Library(db, tenant_id, user.id)
                if release_id:
                    row = managed(library, release_id)
                    title, description = heading(row), row.manifest["changes"]
                    available = active(row.manifest, live_resources(db, tenant_id, [row]))
                    content = admin_detail(library, row, csrf, available)
                else:
                    title = "发布记录"
                    description = "查看各部门可下载的助手版本。撤回后停止新的下载，员工已保存的文件可能保留。"
                    data = history(library, template_id, department_id, cursor)
                    content = ledger(library, data, template_id, department_id)
                response = shell(title, content, tenant_id=tenant_id, tenant_name=library.tenant.name,
                                 active="releases", email=user.email, description=description)
                browser_cookie(response, request, csrf)
                return response
        except ApiError as exc:
            return problem(tenant_id, "releases", exc)

    def execute(request, tenant_id, values, template_id, release_id):
        user = actor(request)
        if values.pop("confirm", "") != "yes":
            raise ApiError(422, "confirmation_required", "请先核对并确认操作。")
        with auth.sessions.begin() as db:
            library = Library(db, tenant_id, user.id, request.state.request_id)
            if template_id:
                try:
                    key = str(UUID(values.pop("key", "")))
                    body = Publish.model_validate(values)
                except (ValidationError, ValueError):
                    raise ApiError(422, "invalid_release", "请重新预览草稿，填写 1 至 500 字的变更摘要。") from None
                release_id = publish(library, template_id, body, key)["id"]
            else:
                withdraw(library, release_id)
        return RedirectResponse(f"/enterprise/{tenant_id}/releases/{release_id}", status_code=303, headers=HEADERS)

    @router.post("/enterprise/{tenant_id}/agents/{template_id}/releases")
    async def create(request: Request, tenant_id: UUID, template_id: UUID):
        try:
            return await run_in_threadpool(execute, request, tenant_id, await posted(request, limit=6), template_id, None)
        except ApiError as exc:
            return problem(tenant_id, "agents", exc)

    @router.post("/enterprise/{tenant_id}/releases/{release_id}/withdraw")
    async def revoke(request: Request, tenant_id: UUID, release_id: UUID):
        try:
            return await run_in_threadpool(execute, request, tenant_id, await posted(request), None, release_id)
        except ApiError as exc:
            return problem(tenant_id, "releases", exc)

    @router.get("/catalog/{tenant_id}")
    @router.get("/catalog/{tenant_id}/{release_id}")
    @router.get("/catalog/{tenant_id}/{release_id}/{artifact}")
    def catalog(request: Request, tenant_id: UUID, release_id: UUID | None = None, cursor: UUID | None = None,
                artifact: Literal["manifest", "download"] | None = None):
        root = f"/catalog/{tenant_id}"
        navigation = group("企业空间", nav_item(root, "部门助手目录", "agents", True))
        navigation += group("个人账号", nav_item("/account", "账号设置", "settings"))
        try:
            user = actor(request)
            with auth.sessions.begin() as db:
                directory = Catalog(db, tenant_id, user.id)
                if release_id:
                    if artifact == "download":
                        return archive_response(directory.read(release_id, download_request=request.state.request_id))
                    row = directory.read(release_id)
                    if artifact == "manifest":
                        filename = f"zeroth-{row.template_id}-v{row.version}.manifest.json"
                        return JSONResponse(row.manifest, headers={
                            **HEADERS, "Content-Disposition": f'attachment; filename="{filename}"',
                            "X-Content-Type-Options": "nosniff",
                        })
                    title, description = heading(row), row.manifest["changes"]
                    content = employee_detail(row)
                else:
                    title = "部门助手目录"
                    description = "按当前部门授权展示可用版本。选择助手，核对工具权限和配置包内容。"
                    content = department_catalog(tenant_id, directory.listing(cursor=cursor))
                return layout(title, content, navigation, root=root, context=directory.tenant.name,
                              area="企业空间", description=description, email=user.email)
        except ApiError as exc:
            if exc.status == 401:
                return RedirectResponse("/account/login", status_code=303, headers=HEADERS)
            message = "当前无法访问，请核对企业状态和部门权限。"
            if exc.code in ("release_not_found", "release_integrity"):
                message = exc.message
            content = (f'<p role="alert">{escape(message)}</p><div class="inline-actions">'
                       f'<a class="button" href="{root}">返回助手目录</a><a href="/account">返回账号设置</a></div>')
            return layout("无法打开助手", content, navigation, root="/account", context="企业空间",
                          area="企业空间", description="", email="", status=exc.status)

    return router
