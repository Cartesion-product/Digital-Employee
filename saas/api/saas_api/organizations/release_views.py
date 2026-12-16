"""Review, version ledger and department catalog views."""

from html import escape
from uuid import uuid4

from sqlalchemy import select

from ..auth.browser import form
from ..models import PasswordIdentity
from .console import badge, empty, icon
from .model_portal import hidden
from .models import Department
from .portal import more
from .releases import latest
from .resource_views import departments


def tool_scope(connectors):
    return {(str(c["id"]), c["url"], c["authorization"], tool): f'{c["name"]} / {tool}'
            for c in connectors for tool in c["tools"]}


def added(previous, targets, connectors, names):
    old = previous.manifest if previous else {"department_ids": [], "connectors": []}
    new_departments = sorted(set(targets) - set(old["department_ids"]))
    tools = tool_scope(connectors)
    additional = sorted(tools.keys() - tool_scope(old["connectors"]).keys())
    diffs = []
    if new_departments:
        diffs.append("新增部门　" + "、".join(escape(names[item]) for item in new_departments))
    if additional:
        diffs.append("新增工具　" + "、".join(escape(tools[item]) for item in additional))
    if not diffs:
        diffs.append("未新增部门或工具权限")
    compare = f"相较 v{previous.version}" if previous else "首次发布"
    return f'<h3>{compare}</h3>' + "".join(f"<p>{diff}</p>" for diff in diffs)


def confirmation(library, data, csrf):
    previous = latest(library, data["id"])
    number = previous.version + 1 if previous else 1
    scope = added(previous, data["template"]["departments"], data["connectors"], departments(library))
    fields = (
        hidden("revision", data["revision"]) + hidden("version", number) + hidden("key", uuid4())
        + '<label>变更摘要<textarea name="changes" maxlength="500" rows="3" required '
        'placeholder="说明本版的用途和变化，员工下载前可见"></textarea></label>'
        '<label class="option"><input type="checkbox" name="confirm" value="yes" required>'
        '已核对可见部门、工具权限和文件内容，确认不含个人资料或凭据</label>'
    )
    path = f'/enterprise/{library.tenant.id}/agents/{data["id"]}/releases'
    return (
        f'<div class="compose release-actions"><section><h2>{icon("releases")}发布 v{number}</h2>{scope}'
        '<p class="quiet">发布后，目标部门的员工即可下载。已有副本保持原样，更新需员工确认。'
        '如需收回旧版的下载权限，请单独撤回旧版。</p></section><section>'
        + form(path, csrf, fields, f"确认发布 v{number}") + '</section></div>'
    )


def department_names(library):
    return {str(d.id): d.name for d in library.db.scalars(
        select(Department).where(Department.tenant_id == library.tenant.id)
    )}


def state(withdrawn, available=True):
    if withdrawn:
        return badge("已撤回", "")
    return badge("已发布", "active") if available else badge("依赖已失效", "failed")


def ledger(library, data, template_id, department_id):
    root = f"/enterprise/{library.tenant.id}"
    path = root + "/releases"
    names = department_names(library)
    title = "全部版本"
    if template_id:
        title = escape(library.resource("agents", template_id).name)
    if department_id:
        title = escape(names.get(str(department_id), "部门")) + " · 发布历史"
    clear = f'<a href="{path}">查看全部</a>' if template_id or department_id else ""
    rows = ""
    for item in data["items"]:
        targets = "、".join(escape(names[key]) for key in item["department_ids"])
        rows += (
            f'<tr><td><a href="{path}/{item["id"]}">{escape(item["name"])} · v{item["version"]}</a>'
            f'<code>SHA-256　{item["sha256"][:12]}…</code></td><td>{state(item["withdrawn_at"], item["available"])}</td>'
            f'<td>{targets}</td><td>{escape(item["changes"])}</td><td>{escape(item["publisher"] or "—")}'
            f'<code>{item["created_at"]:%Y-%m-%d %H:%M} UTC</code></td></tr>'
        )
    table = (
        '<div class="table-wrap"><table><thead><tr><th>助手与版本</th><th>状态</th><th>可见部门</th>'
        f'<th>变更摘要</th><th>发布人</th></tr></thead><tbody>{rows}</tbody></table></div>'
        + more(path, data["next_cursor"], template_id=template_id, department_id=department_id)
    ) if rows else empty("releases", "暂无发布记录", "从助手模板打开草稿，预览并确认发布范围。")
    return (f'<section><div class="row"><h2>{icon("releases")}{title}</h2><div class="inline-actions">{clear}'
            f'<a class="button" href="{root}/agents">选择助手模板 →</a></div></div>{table}</section>')


def department_catalog(tenant_id, data):
    path = f"/catalog/{tenant_id}"
    rows = ""
    for item in data["items"]:
        rows += (
            f'<tr><td><a href="{path}/{item["id"]}">{escape(item["name"])} · v{item["version"]}</a></td>'
            f'<td>{escape(item["changes"])}</td><td>{item["created_at"]:%Y-%m-%d}</td>'
            f'<td><a href="{path}/{item["id"]}">查看与下载 →</a></td></tr>'
        )
    if not rows:
        return empty("agents", "暂无可下载的助手", "这里只展示企业已发布到你当前部门的版本。")
    return (
        '<section><div class="table-wrap"><table><thead><tr><th>助手与版本</th><th>变更摘要</th>'
        f'<th>发布日期</th><th>操作</th></tr></thead><tbody>{rows}</tbody></table></div>'
        + more(path, data["next_cursor"])
        + '<p class="quiet">下载前可查看技能文件、工具权限和版本摘要。下载不会自动安装或授予工具权限。</p></section>'
    )


def details(row):
    m = row.manifest
    skills = "".join(f'<p>{escape(s["name"])} · {escape(s["version"])}</p><code>{escape(s["entry"])}</code>'
                     for s in m["skills"])
    connections = ""
    for c in m["connectors"]:
        auth = "员工需另行授权" if c["authorization"] == "employee" else "企业受控代理"
        connections += (f'<p>{escape(c["name"])} · v{escape(c["version"])} · {auth}</p>'
                        f'<code>{escape(c["url"])}</code><code>{escape("、".join(c["tools"]))}</code>')
    files = "".join(f'<tr><td>{escape(f["path"])}</td><td>{f["bytes"]:,}</td><td>{f["sha256"]}</td></tr>'
                    for f in m["files"])
    return (
        f'<dl class="release-meta"><div><dt>发布版本</dt><dd>v{row.version} · 草稿 {row.revision}</dd></div>'
        f'<div><dt>发布时间</dt><dd>{row.created_at:%Y-%m-%d %H:%M} UTC</dd></div>'
        f'<div><dt>首选模型</dt><dd>{escape(m["model_preference"] or "跟随成员默认模型")}</dd></div>'
        f'<div><dt>配置包</dt><dd>{len(m["files"])} 个文件 · {m["bytes"]:,} 字节</dd></div></dl>'
        f'<div class="compose release-info"><section><h2>{icon("skills")}技能版本</h2>{skills or "未引用技能"}</section>'
        f'<section><h2>{icon("connectors")}连接与工具</h2>{connections or "未引用连接"}</section></div>'
        f'<section class="release-files"><h2>{icon("lock")}文件校验</h2>'
        f'<code>ZIP · SHA-256　{m["sha256"]}</code>'
        f'<div class="table-wrap"><table><thead><tr><th>文件路径</th><th>字节</th><th>SHA-256</th></tr></thead>'
        f'<tbody>{files}</tbody></table></div><details><summary>Ed25519 签名信息</summary>'
        f'<code>公钥标识　{escape(m["key_id"])}</code><code>签名　{escape(m["signature"])}</code></details></section>'
    )


def admin_detail(library, row, csrf, available):
    root = f"/enterprise/{library.tenant.id}"
    names = department_names(library)
    m = row.manifest
    targets = "、".join(escape(names[key]) for key in m["department_ids"])
    previous = latest(library, row.template_id, row.version)
    comparison = added(previous, m["department_ids"], m["connectors"], names)
    email = library.db.scalar(select(PasswordIdentity.email).where(PasswordIdentity.user_id == row.actor_id))
    action = ""
    if not row.withdrawn_at:
        action = (
            '<section class="release-actions"><details><summary>撤回此版本</summary>'
            '<p>所有目标部门将无法再下载此版本。已复制到员工设备上的文件可能保留，其他版本不受影响。</p>'
            + form(f"{root}/releases/{row.id}/withdraw", csrf, hidden("confirm", "yes"), f"确认撤回 v{row.version}")
            + '</details></section>'
        )
    return (
        f'<section class="review"><div class="row">{state(row.withdrawn_at, available)}<div class="inline-actions">'
        f'<a href="{root}/releases?template_id={row.template_id}">版本历史</a>'
        f'<a class="button" href="{root}/agents/{row.template_id}">打开助手模板 →</a></div></div>'
        f'<p>发布人　{escape(email or "—")}　·　可见部门　{targets}</p>{comparison}</section>'
        + details(row) + action
    )


def employee_detail(row):
    path = f"/catalog/{row.tenant_id}/{row.id}"
    return (
        f'<section><div class="row"><a href="/catalog/{row.tenant_id}">← 返回助手目录</a>'
        f'<div class="inline-actions"><a href="{path}/manifest">保存签名清单</a>'
        f'<a class="button" href="{path}/download">{icon("releases")}下载 v{row.version} 配置包</a></div></div>'
        '<p class="quiet">下载时会重新核对部门权限。请同时保存清单和 ZIP，下载不会自动安装或开通服务。'
        '实际可用模型以当前账号的企业权限为准。</p></section>' + details(row)
    )
