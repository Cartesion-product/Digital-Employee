"""Same-origin skill uploads, connector definitions and template editor."""

from html import escape
from secrets import compare_digest, token_urlsafe
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from ..auth.browser import BROWSER_COOKIE, HEADERS, SESSION_COOKIE, browser_cookie
from ..auth.service import AuthService
from ..errors import ApiError
from .console import ENTERPRISE, shell
from .definitions import Kind
from .enterprise import ENTERPRISE_ERRORS, enterprise_problem
from .release_views import confirmation
from .resource_views import CREATE, DESCRIPTIONS, directory, editor, history, preview
from .resources import Library, test_connection


def problem(tenant_id, kind, exc):
    path = f"/enterprise/{tenant_id}/{kind}"
    if exc.status in (401, 403, 404):
        return enterprise_problem(tenant_id, exc, "/account", "返回账号")
    message = ENTERPRISE_ERRORS.get(exc.code, exc.message) if exc.code != "idempotency_conflict" else exc.message
    if exc.code == "invalid_departments":
        message = "请选择本企业仍在使用的部门。"
    return shell(
        "未能完成操作",
        f'<p role="alert">{escape(message)}</p><a href="{path}">返回{ENTERPRISE[kind][0]}</a>',
        exc.status, tenant_id=tenant_id, active=kind,
    )


async def submitted(request, kind, action):
    length = request.headers.get("content-length", "")
    if not length.isdecimal() or int(length) > 700 * 1024:
        raise ApiError(422, "upload_limit", "表单过大，请检查文件大小。")
    async with request.form(max_files=16, max_fields=230, max_part_size=524288) as data:
        cookie = request.cookies.get(BROWSER_COOKIE, "")
        csrf = data.get("csrf")
        if not cookie or not isinstance(csrf, str) or not compare_digest(cookie.encode(), csrf.encode()):
            raise ApiError(403, "invalid_browser_request", "请重新打开表单。")
        try:
            revision = int(str(data.get("revision")))
            if action != "save":
                return revision, None, None
            key = str(UUID(str(data.get("key"))))
        except ValueError:
            raise ApiError(422, "invalid_request", "提交信息已过期，请刷新重试。") from None
        values = {k: v for k, v in data.items() if k not in {"csrf", "key", "revision", "files"}}
        if kind == "skills":
            files = {}
            for item in data.getlist("files"):
                if not isinstance(item, UploadFile) or not item.filename or item.filename in files:
                    raise ApiError(422, "invalid_file", "请上传文件并检查是否重名。")
                try:
                    files[item.filename] = (await item.read()).decode("utf-8-sig")
                except UnicodeDecodeError:
                    raise ApiError(422, "invalid_file", "请上传 UTF-8 文本。") from None
            names = str(data.get("manifest", "")).replace("，", ",").split(",")
            values.update(files=files, manifest=[name.strip() for name in names], dependencies=data.getlist("dependencies"))
        elif kind == "connectors":
            values["tools"] = str(data.get("tools", "")).replace(",", " ").split()
        else:
            tools = []
            for ref in data.getlist("tools"):
                version, _, tool = str(ref).partition(":")
                tools.append({"version_id": version, "tool": tool})
            values.update(tools=tools, skills=data.getlist("skills"), departments=data.getlist("departments"),
                          model_preference=data.get("model_preference") or None)
        return revision, key, values


def resource_portal(auth: AuthService):
    router = APIRouter(prefix="/enterprise/{tenant_id}/{kind}", include_in_schema=False)

    def account(request):
        return auth.account(request.cookies.get(SESSION_COOKIE, ""), client="web")

    @router.get("")
    @router.get("/{item}")
    def show(request: Request, tenant_id: UUID, kind: Kind, item: str = "", version_id: UUID | None = None,
             q: str = "", cursor: UUID | None = None):
        path = f"/enterprise/{tenant_id}/{kind}"
        title = ENTERPRISE[kind][0]
        csrf = request.cookies.get(BROWSER_COOKIE) or token_urlsafe(32)
        try:
            actor = account(request)
            with auth.sessions() as db:
                library = Library(db, tenant_id, actor.id)
                if not item:
                    content = directory(library.listing(kind, q, cursor), path, kind, q[:100])
                else:
                    content = f'<a href="{path}">← 返回{title}</a>'
                    row = None
                    values = {}
                    title = CREATE[kind]
                    if item != "new":
                        row = library.resource(kind, UUID(item))
                        current = library.current(row)
                        if version_id:
                            current = next((v for v in library.history(row) if v.id == version_id), None)
                            if not current:
                                raise ApiError(404, "version_not_found", "此版本不存在。")
                        title = row.name
                        content += history(library, row, current, path, csrf)
                        values = current.definition
                        if current.revision != row.revision:
                            content += '<p>正在查看历史版本。保存会创建新版本，不会覆盖原记录。</p>'
                    if not row or row.active:
                        content += editor(library, kind, path, csrf, row, values)
                response = shell(title, content, tenant_id=tenant_id, tenant_name=library.tenant.name,
                                 active=kind, email=actor.email, description=DESCRIPTIONS[kind])
                browser_cookie(response, request, csrf)
                return response
        except ValueError:
            return problem(tenant_id, kind, ApiError(404, "resource_not_found", "资源不存在。"))
        except ApiError as exc:
            return problem(tenant_id, kind, exc)

    def execute(request, tenant_id, kind, resource_id, action, data):
        revision, key, values = data
        actor = account(request)
        if action == "test" and kind == "connectors":
            test_connection(auth, tenant_id, actor.id, resource_id, revision, request.state.request_id)
        elif action == "preview" and kind == "agents":
            with auth.sessions() as db:
                library = Library(db, tenant_id, actor.id)
                result = library.preview(resource_id, revision)
                back = f'<a href="/enterprise/{tenant_id}/agents/{resource_id}">← 返回草稿</a>'
                review = back + preview(library, result) + confirmation(library, result, request.cookies[BROWSER_COOKIE])
                return shell("下载前预览", review, active=kind,
                             tenant_id=tenant_id, tenant_name=library.tenant.name, email=actor.email)
        else:
            with auth.sessions.begin() as db:
                library = Library(db, tenant_id, actor.id, request.state.request_id)
                if action == "disable":
                    library.disable(kind, resource_id, revision)
                elif action == "save":
                    resource_id = library.save(kind, values, key, resource_id, revision)["id"]
                else:
                    raise ApiError(404, "invalid_action", "操作不存在。")
        return RedirectResponse(f"/enterprise/{tenant_id}/{kind}/{resource_id}", status_code=303, headers=HEADERS)

    @router.post("")
    @router.post("/{resource_id}")
    @router.post("/{resource_id}/{action}")
    async def submit(request: Request, tenant_id: UUID, kind: Kind, resource_id: UUID | None = None, action: str = "save"):
        try:
            data = await submitted(request, kind, action)
            return await run_in_threadpool(execute, request, tenant_id, kind, resource_id, action, data)
        except ApiError as exc:
            return problem(tenant_id, kind, exc)

    return router
