"""HTML for the enterprise resource library and pre-download review."""

from html import escape
from uuid import uuid4

from sqlalchemy import select

from ..auth.browser import field, form
from ..catalog import choices
from .console import ENTERPRISE, badge, empty, icon
from .connector_auth import admin_overview
from .model_portal import hidden
from .models import Department
from .portal import more

DESCRIPTIONS = {
    "skills": "保存技能文件与依赖版本。更新技能时，已有助手仍引用原版本。",
    "connectors": "登记企业服务和允许使用的工具。连通性测试不会授予员工访问权限。",
    "agents": "编排助手的角色、工作步骤和可用资源。预览并确认目标部门后再发布。",
}
CREATE = {"skills": "上传技能", "connectors": "新建连接", "agents": "新建助手"}


def directory(data, path, kind, q):
    rows = ""
    for item in data["items"]:
        label = {"skills": "可用", "agents": "草稿", "connectors": "定义已保存"}[kind]
        state = badge(label, "pending" if kind == "agents" else "active") if item["active"] else badge("已停用", "")
        check = ""
        if kind == "connectors":
            result = {True: "服务可达", False: "服务不可达", None: "未测试"}[item["reachable"]]
            check = f'<td>{result}</td>'
        link = f'{path}/{item["id"]}'
        rows += (
            f'<tr><td><a href="{link}">{escape(item["name"])}</a></td><td>{state}</td>'
            f'<td>第 {item["revision"]} 版</td>{check}<td><a href="{link}">查看详情 →</a></td></tr>'
        )
    head = "<th>连接状态</th>" if kind == "connectors" else ""
    fallback = empty(kind, "没有匹配的资源" if q else "暂无记录", "更换搜索词或创建新资源。")
    return (
        f'<section><div class="row"><h2>{icon(kind)}{ENTERPRISE[kind][0]}</h2>'
        f'<a class="button" href="{path}/new">{icon("plus")}{CREATE[kind]}</a></div>'
        f'<form class="search"><input aria-label="按名称搜索" name="q" value="{escape(q)}" placeholder="按名称搜索">'
        f'<button>搜索</button></form><div class="table-wrap"><table><thead><tr><th>名称</th><th>状态</th>'
        f'<th>修订</th>{head}<th>操作</th></tr></thead><tbody>{rows}</tbody></table></div>'
        f'{"" if rows else fallback}{more(path, data["next_cursor"], q=q)}</section>'
    )


def area(key, label, values, hint=""):
    return (f'<label>{label}<textarea name="{key}" rows="4" required maxlength="8000" placeholder="{hint}">'
            f'{escape(values.get(key, ""))}</textarea></label>')


def boxes(name, title, items, selected, hint):
    options = "".join(
        f'<label class="option"><input type="checkbox" name="{name}" value="{escape(str(value))}"'
        f'{" checked" if str(value) in selected else ""}>{escape(label)}</label>' for value, label in items
    )
    unavailable = set(selected) - {str(value) for value, _ in items}
    if unavailable:
        options += '<p role="alert">有已选项停用或失效，请取消勾选并重新配置。</p>'
        for value in sorted(unavailable):
            options += (f'<label class="option"><input type="checkbox" name="{name}" value="{escape(value)}" checked>'
                        f'已失效 · {escape(value)}</label>')
    return f'<fieldset><legend>{title}</legend>{options or hint}</fieldset>'


def departments(library):
    return {str(d.id): d.name for d in library.db.scalars(select(Department).where(
        Department.tenant_id == library.tenant.id, Department.active
    ).order_by(Department.name, Department.id))}


def editor(library, kind, path, csrf, row, values):
    name = field("name", "名称", value=values.get("name", ""))
    blocks = ""
    if kind != "connectors":
        items = [(v.id, f"{r.name} · {v.version}") for r, v in library.available("skills")
                 if not row or row.id != r.id]
        key = "skills" if kind == "agents" else "dependencies"
        blocks = boxes(key, "技能版本" if kind == "agents" else "依赖技能", items,
                       values.get(key, []), "暂无可选技能")
    if kind == "agents":
        models = '<option value="">跟随成员可用的默认模型</option>'
        preferred = values.get("model_preference")
        available = choices(library.db, library.tenant)
        if preferred and preferred not in {m.code for m in available}:
            models += f'<option selected value="{escape(preferred)}">原模型已不可用，请重新选择</option>'
        for model in available:
            selected = " selected" if preferred == model.code else ""
            models += f'<option value="{escape(model.code)}"{selected}>{escape(model.label)} · {escape(model.code)}</option>'
        main = (
            name + area("role", "角色说明", values, "说明助手的职责与交付要求")
            + area("steps", "任务步骤", values, "按执行顺序逐行填写")
            + f'<label>默认模型<select name="model_preference">{models}</select></label>'
            '<p>仅列出企业可用模型。成员个人权限仍然生效。</p>'
        )
        tools = [(f"{v.id}:{tool}", f"{r.name} · v{v.revision} / {tool}")
                 for r, v in library.available("connectors") for tool in v.definition["tools"]]
        selected_tools = [f'{t["version_id"]}:{t["tool"]}' for t in values.get("tools", [])]
        blocks += boxes("tools", "MCP 工具", tools, selected_tools, "暂无可选工具")
        blocks += boxes("departments", "可见部门 · 必选", list(departments(library).items()),
                        values.get("departments", []), "请先创建部门")
        submit = "保存草稿"
    elif kind == "skills":
        main = (name + area("description", "技能说明", values)
                + field("version", "版本号", value="" if row else "1.0.0")
                + area("changes", "变更摘要", {}))
        blocks = (
            field("entry", "入口文件", value=values.get("entry", "SKILL.md"))
            + field("manifest", "文件清单，多个文件用逗号分隔", value=", ".join(values.get("manifest", ["SKILL.md"])))
            + '<label>上传文件<input type="file" name="files" accept=".md,.txt" multiple required></label>'
            '<p>仅支持 UTF-8 的 Markdown 和纯文本，最多 16 个文件，共 512 KiB。请移除凭据。</p>' + blocks
        )
        submit = "保存技能版本"
    else:
        proxy = ' selected' if values.get("authorization") == "proxy" else ""
        main = (name + field("url", "服务地址", "url", values.get("url", ""))
                + f'<label>授权方式<select name="authorization"><option value="employee">员工单独授权</option>'
                f'<option value="proxy"{proxy}>企业受控代理</option></select></label>')
        blocks = area("tools", "允许工具", {"tools": "\n".join(values.get("tools", []))}, "每行一个工具标识")
        blocks += '<p>服务地址需由平台批准后才能测试。请勿填写密钥或访问令牌。</p>'
        submit = "保存连接定义"
    action = f"{path}/{row.id}" if row else path
    return (
        f'<form class="editor" action="{action}" method="post" enctype="multipart/form-data">'
        + hidden("csrf", csrf) + hidden("key", uuid4()) + hidden("revision", row.revision if row else 0)
        + f'<div class="compose"><section><h2>{icon(kind)}基本信息</h2>{main}</section>'
        f'<section class="panel"><h2>资源配置</h2>{blocks}<button>{submit}</button></section></div></form>'
    )


def history(library, row, current, path, csrf):
    root = f"{path}/{row.id}"
    action = hidden("revision", row.revision)
    buttons = ""
    if row.active:
        if row.kind == "connectors" and row.revision == current.revision:
            buttons = form(root + "/test", csrf, action, "测试连接")
        if row.kind == "agents" and row.revision == current.revision:
            buttons = (f'<a href="/enterprise/{row.tenant_id}/releases?template_id={row.id}">发布历史</a>'
                       + form(root + "/preview", csrf, action, "下载前预览"))
        elif row.kind != "agents" and row.revision == current.revision:
            buttons += form(root + "/disable", csrf, action + hidden("action", "disable"), "停用")
    info = ""
    if row.kind == "skills":
        info = (f'<p>{escape(current.definition["description"])}</p>'
                f'<p>变更摘要　{escape(current.definition["changes"])}</p>')
    if row.kind == "connectors":
        state = {True: "服务可达", False: "服务不可达", None: "尚未测试"}[row.reachable]
        if current.revision != row.revision:
            state = "历史定义"
        auth = "员工需另行授权" if current.definition["authorization"] == "employee" else "企业受控代理"
        checked = f" · {row.checked_at:%Y-%m-%d %H:%M} UTC" if row.checked_at and current.revision == row.revision else ""
        overview = admin_overview(library.db, library.tenant.id, library.actor, row.id)
        if overview["authorization"] == "proxy":
            grants = " · 代理已配置" if overview["proxy_configured"] else " · 待管理员配置"
        else:
            counts = overview["grant_counts"]
            grants = (f' · 在职员工授权 {counts["authorized"]} · 待授权 {counts["required"]} · '
                      f'已过期 {counts["expired"]} · 已撤销 {counts["revoked"]}')
        info = f'<p>定义已保存 · {state}{checked} · {auth}{grants}</p>'
        if row.active and overview["authorization"] == "proxy" and current.revision == row.revision:
            proxy_label = "更新企业代理凭据" if overview["proxy_configured"] else "配置企业代理凭据"
            buttons += form(
                root + "/proxy", csrf,
                action + field("credential", "企业代理凭据", "password", autocomplete="new-password"),
                proxy_label,
            )
    links = "".join(
        f'<a href="{root}?version_id={v.id}">{escape(v.version)} · {v.created_at:%Y-%m-%d %H:%M} UTC</a>'
        for v in library.history(row)
    )
    state = badge("当前版本" if current.revision == row.revision else "历史版本", "pending") if row.active else badge("已停用", "")
    files = ""
    if row.kind == "skills":
        files = "".join(f'<details><summary>{escape(name)}</summary><pre>{escape(content)}</pre></details>'
                        for name, content in current.definition["files"].items())
    return (
        f'<section><div class="row"><h2>{escape(current.definition["name"])} · {escape(current.version)} {state}</h2>'
        f'<div class="inline-actions">{buttons}</div></div>{info}{files}'
        f'<details><summary>版本历史 · {row.revision}</summary><div class="version-list">{links}</div></details></section>'
    )


def preview(library, data):
    agent = data["template"]
    names = departments(library)
    targets = "、".join(escape(names[key]) for key in agent["departments"])
    preferred = agent["model_preference"]
    model = "跟随成员可用的默认模型"
    if preferred:
        model = next((m.label for m in choices(library.db, library.tenant) if m.code == preferred), preferred)
    access = data["model_access"]
    skills = ""
    for skill in data["skills"]:
        files = "".join(
            f'<p>{escape(f["path"])} · {f["bytes"]} 字节</p><code>SHA-256 {f["sha256"]}</code>' for f in skill["files"]
        )
        skills += f'<h3>{escape(skill["name"])} · {escape(skill["version"])}</h3>{files}'
    connectors = ""
    for item in data["connectors"]:
        auth = "员工需另行授权" if item["authorization"] == "employee" else "企业受控代理"
        connectors += (
            f'<h3>{escape(item["name"])} · v{item["revision"]}</h3><p>{auth} · {escape(item["url"])}</p>'
            f'<code>{escape("、".join(item["tools"]))}</code>'
        )
    return (
        f'<section class="review"><div class="row"><h2>{escape(agent["name"])} · 草稿 {data["revision"]}</h2>'
        f'{badge("校验通过", "active")}</div><p>可见部门　{targets}</p><p>默认模型　{escape(model)}</p>'
        f'<div class="access-count"><span>可用默认模型 <strong>{access["allowed"]}</strong> 人</span>'
        f'<span>需另选模型 <strong>{access["alternative"]}</strong> 人</span>'
        f'<span>无可用模型 <strong>{access["blocked"]}</strong> 人</span>'
        f'<a href="/enterprise/{library.tenant.id}/models">查看模型权限 →</a></div>'
        f'<h3>角色说明</h3><pre>{escape(agent["role"])}</pre><h3>任务步骤</h3><pre>{escape(agent["steps"])}</pre></section>'
        f'<div class="compose"><section><h2>{icon("skills")}技能文件</h2>{skills or "未引用技能"}</section>'
        f'<section><h2>{icon("connectors")}连接与工具</h2>{connectors or "未引用连接"}</section></div>'
    )
