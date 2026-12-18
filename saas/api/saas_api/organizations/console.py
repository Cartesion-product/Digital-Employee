"""Shared server-rendered navigation and components for both management consoles."""

from base64 import b64encode
from datetime import UTC
from decimal import Decimal
from hashlib import sha256
from html import escape
from pathlib import Path
from uuid import UUID

from fastapi.responses import HTMLResponse

from ..web import HEAD, HEADERS
from .context import AccountContext
from ..credits import CreditBalance, CreditEntryPage, units_to_points

# Only this fixed appearance script runs in the console. Login and authorization remain script-free.
PREFERENCES = Path(__file__).with_name("preferences.js").read_text(encoding="utf-8")
SCRIPT_HASH = b64encode(sha256(PREFERENCES.encode()).digest()).decode()
PORTAL_HEADERS = {
    **HEADERS,
    "Content-Security-Policy": HEADERS["Content-Security-Policy"]
    + f"; script-src 'sha256-{SCRIPT_HASH}'",
}

ICONS = {
    "fold": "M3 4v16M20 12H7m6-6-6 6 6 6",
    "menu": "M3 5h18M3 12h18M3 19h18",
    "jump": "M6 18 18 6M6 6h12v12",
    "settings": "M4 5h16v12H4zM8 21h8M12 17v4",
    "lock": "M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3M12 14v3",
    "skills": "M3 5l5-2 8 2 5-2v16l-5 2-8-2-5 2zM8 3v16M16 5v16",
    "connectors": "M8 3v5m8-5v5M5 8h14v3a7 7 0 0 1-14 0zM12 18v4",
    "agents": "M4 6h16v14H4zM12 2v4M2 11v4m20-4v4M8 11v2m8-2v2M9 17h6",
    "releases": "M12 3v12m-5-5 5 5 5-5M4 14v6h16v-6",
    "models": "M12 2l10 5-10 5L2 7zM2 12l10 5 10-5M2 17l10 5 10-5",
    "tenants": "M3 21h18M5 21V4h10v17M15 9h4v12M9 8h2m-2 4h2m-2 4h2",
    "users": "M15 21v-2a5 5 0 0 0-5-5H7a5 5 0 0 0-5 5v2M12 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0M16 4q6 3 0 7m1 4q5 1 5 6",
    "calls": "M2 12h5l3-9 4 18 3-9h5",
    "products": "M4 7h16l-1.5 13h-13zM8 7a4 4 0 0 1 8 0M9 12h.01M15 12h.01",
    "quota": "M4 6h16M4 12h10M4 18h6m7-5 2 2 4-5",
    "audit": "M5 3h14v18H5zM9 8h6m-6 4h6m-6 4h3",
    "departments": "M9 3h6v5H9zM3 16h6v5H3zm12 0h6v5h-6zM12 8v4M6 16v-4h12v4",
    "invitations": "M3 5h18v14H3zM3 6l9 7 9-7",
    "account": "M16 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0M4 21a8 7 0 0 1 16 0",
    "active": "M21 12a9 9 0 1 1-9-9q2 0 4 1M8 11l4 4 9-10",
    "pause": "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M10 9v6m4-6v6",
    "plus": "M5 12h14M12 5v14",
}
OPS = {
    "tenants": ("企业管理", "tenants"),
    "users": ("账号管理", "users"),
    "models": ("模型管理", "models"),
    "calls": ("模型调用", "calls"),
    "products": ("套餐与积分包", "products"),
    "orders": ("支付订单", "audit"),
    "refunds": ("退款核对", "audit"),
    "reconciliation": ("运营对账", "audit"),
    "audit": ("运营审计", "audit"),
}
ENTERPRISE = {
    "departments": ("部门管理", "departments"),
    "members": ("成员管理", "users"),
    "invitations": ("员工邀请", "invitations"),
    "models": ("模型权限", "models"),
    "skills": ("技能库", "skills"),
    "connectors": ("MCP 连接", "connectors"),
    "agents": ("助手模板", "agents"),
    "releases": ("发布记录", "releases"),
    "limits": ("额度管理", "quota"),
    "usage": ("用量分析", "calls"),
    "billing": ("会员与积分", "products"),
}


def icon(key: str) -> str:
    return (
        '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.7" '
        f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="{ICONS[key]}"/></svg>'
    )


def metrics(*items: tuple[str, str, int | Decimal]) -> str:
    return (
        '<dl class="metrics">'
        + "".join(
            f"<div><dt>{icon(symbol)}{label}</dt><dd>{number:,}</dd></div>"
            for symbol, label, number in items
        )
        + "</dl>"
    )


def badge(label: str, tone: str) -> str:
    return f'<span class="badge {tone}">{label}</span>'


def empty(symbol: str, title: str, hint: str) -> str:
    return (
        f'<div class="empty">{icon(symbol)}<strong>{title}</strong><p>{hint}</p></div>'
    )


def nav_item(url: str, label: str, symbol: str, active: bool = False) -> str:
    current = ' aria-current="page"' if active else ""
    return (
        f'<a href="{url}" title="{label}" aria-label="{label}"{current}>'
        f"{icon(symbol)}<span>{label}</span></a>"
    )


def group(label: str, items: str) -> str:
    return f'<div class="nav-group"><strong>{label}</strong>{items}</div>'


def menu(routes: dict, root: str, active: str, groups: dict) -> str:
    return "".join(
        group(
            label,
            "".join(
                nav_item(f"{root}/{key}", *routes[key], active == key) for key in keys
            ),
        )
        for label, keys in groups.items()
    )


def layout(
    title: str,
    content: str,
    navigation: str,
    *,
    root: str,
    context: str,
    area: str,
    description: str,
    email: str,
    status: int = 200,
) -> HTMLResponse:
    heading = escape(title)
    name = escape(email.partition("@")[0]) or "我的账号"
    initials = escape(email.partition("@")[0][:2].upper()) or "我"
    return HTMLResponse(
        HEAD + f"<title>{escape(context)} · {heading} · Zeroth AI</title>"
        f'<script>{PREFERENCES}</script><link rel="stylesheet" href="/ops/style.css">'
        '</head><body class="portal"><aside class="rail">'
        '<button type="button" class="rail-toggle" aria-controls="navigation" aria-label="收起导航">'
        f"{icon('fold')}{icon('menu')}</button>"
        f'<a class="brand" href="{root}" aria-label="Zeroth AI 首页">'
        f'<img src="/account/zeroth.svg" alt=""><span>Zeroth AI<small>{area}</small></span></a>'
        '<div id="navigation">'
        f'<a class="identity-row" href="/account" title="账号设置" aria-label="查看我的账号设置">{icon("account")}'
        f"<span>{name}</span><small>账号</small>{icon('jump')}</a>"
        f'<a class="scope" href="{root}" title="{escape(context)}"><span>当前空间</span>'
        f"<strong>{escape(context)}</strong></a>"
        f'<nav aria-label="主导航">{navigation}</nav>'
        f'<a class="profile" href="/account" aria-label="我的账号" title="我的账号"><b>{initials}</b>'
        f"<span>{name}<small>{escape(email)}</small></span></a></div></aside>"
        f'<main class="workspace"><header><span aria-hidden="true">//</span>{escape(context)}　/　{heading}</header>'
        f'<div class="heading"><h1>{heading}</h1><p>{escape(description)}</p></div>'
        f"{content}</main></body></html>",
        status_code=status,
        headers=PORTAL_HEADERS,
    )


def shell(
    title: str,
    content: str,
    status: int = 200,
    *,
    active: str = "",
    tenant_id: UUID | None = None,
    tenant_name: str = "",
    description: str = "",
    email: str = "",
) -> HTMLResponse:
    root = f"/enterprise/{tenant_id}" if tenant_id else "/ops"
    area = "企业管理" if tenant_id else "平台运营"
    groups = (
        {
            "组织管理": ("departments", "members", "invitations"),
            "模型与资源": ("models", "skills", "connectors", "agents", "releases"),
            "计费管理": ("usage", "billing", "limits"),
        }
        if tenant_id
        else {
            "平台管理": ("tenants", "users"),
            "运营管理": (
                "models", "calls", "products", "orders", "refunds", "reconciliation", "audit"
            ),
        }
    )
    if status == 403:
        root = "/account"
        groups = {}
    navigation = menu(ENTERPRISE if tenant_id else OPS, root, active, groups)
    navigation += group("个人账号", nav_item("/account", "账号设置", "settings"))
    return layout(
        title,
        content,
        navigation,
        root=root,
        context=tenant_name or area,
        area=area,
        email=email,
        description=description,
        status=status,
    )


def account_page(email: str, context: AccountContext, logout: str) -> HTMLResponse:
    navigation = group(
        "个人账号",
        nav_item("/account", "账号设置", "account", True)
        + nav_item("/account/orders", "购买与订单", "products")
        + nav_item("/join", "接受企业邀请", "invitations")
        + nav_item("#security", "账号安全", "lock"),
    )
    shortcuts = ""
    if "platform.tenants.manage" in context.platform_permissions:
        navigation += menu(OPS, "/ops", "", {"平台运营": tuple(OPS)})
        shortcuts += f'<a class="button" href="/ops">{icon("tenants")}平台运营</a>'
    spaces = "<p>个人空间</p>"
    for member in context.memberships:
        role = "企业管理员" if member.role == "admin" else "员工"
        status = " · 已停用" if member.status == "suspended" else ""
        departments = "、".join(escape(dept.name) for dept in member.departments)
        spaces += f"<p>{escape(member.tenant_name)} · {role}{status}</p>"
        if departments:
            spaces += f'<p class="quiet">所属部门　{departments}</p>'
        if "catalog.read" in member.permissions:
            spaces += f'<p><a href="/catalog/{member.tenant_id}">部门助手目录 →</a></p>'
        if "tenant.departments.manage" in member.permissions:
            root = f"/enterprise/{member.tenant_id}"
            navigation += menu(
                ENTERPRISE,
                root,
                "",
                {
                    "企业管理": ("departments", "members", "invitations"),
                    "模型与资源": (
                        "models",
                        "skills",
                        "connectors",
                        "agents",
                        "releases",
                    ),
                },
            )
            shortcuts += (
                f'<a class="button" href="{root}">{icon("departments")}企业管理</a>'
            )
    content = (
        f'<section class="account-links"><p>登录邮箱　{escape(email)}</p><div class="inline-actions">'
        f'{shortcuts}<a class="button" href="/account/credits">{icon("audit")}积分与账本</a>'
        f'<a class="button" href="/join">{icon("invitations")}接受企业邀请</a></div></section>'
        '<section class="display"><h2>显示设置</h2><div class="switches">'
        '<label><input id="contrast" type="checkbox" role="switch">增强对比度</label>'
        '<label><input id="light-mode" type="checkbox" role="switch">浅色模式</label></div></section>'
        f'<section class="spaces"><h2>工作空间</h2>{spaces}</section>'
        '<section id="security"><h2>账号安全</h2><p>退出当前浏览器的登录不会影响桌面客户端。</p>'
        f'<div class="inline-actions"><a class="button" href="/account/recover">{icon("lock")}重置密码</a>{logout}</div>'
        "</section>"
    )
    return layout(
        "账号设置",
        content,
        navigation,
        root="/account",
        context="个人空间",
        area="个人账号",
        email=email,
        description="管理登录信息、工作空间和显示偏好。",
    )


def _points(units: int) -> str:
    return format(units_to_points(units), ",.4f").rstrip("0").rstrip(".")


def credits_page(
    email: str,
    context: AccountContext,
    balance: CreditBalance,
    ledger: CreditEntryPage,
    tenant_id: UUID | None,
):
    spaces = [('<a href="/account/credits">个人空间</a>', tenant_id is None)]
    spaces.extend(
        (
            f'<a href="/account/credits?tenant_id={member.tenant_id}">{escape(member.tenant_name)} · 企业共享池</a>',
            tenant_id == member.tenant_id,
        )
        for member in context.memberships
        if "model.invoke" in member.permissions
    )
    selector = (
        '<nav class="credit-spaces" aria-label="选择积分空间">'
        + "".join(
            f'<span class="badge {"active" if active else ""}">{label}</span>'
            for label, active in spaces
        )
        + "</nav>"
    )
    rows = "".join(
        "<tr>"
        f'<td><time datetime="{item.created_at.isoformat()}">{item.created_at.astimezone(UTC):%Y-%m-%d %H:%M:%S} UTC</time></td>'
        f"<td>{'积分入账' if item.entry_type == 'grant' else '模型调用扣费' if item.entry_type == 'spend' else '冲正'}</td>"
        f'<td class="credit-amount">{_points(item.amount_units)} 分</td>'
        f"<td>{escape(item.source_type)}<code>{escape(item.source_key)}</code></td></tr>"
        for item in ledger.items
    )
    next_page = (
        f'<a class="next" href="/account/credits?{("tenant_id=" + str(tenant_id) + "&") if tenant_id else ""}cursor={ledger.next_cursor}">更早记录 →</a>'
        if ledger.next_cursor
        else ""
    )
    content = (
        f'{selector}<section class="credit-summary"><div><span>当前可用</span><strong>{_points(balance.available_units)}</strong>'
        f"<small>积分</small></div><div><span>账户余额</span><strong>{_points(balance.balance_units)}</strong>"
        "<small>积分 · 已入账累计扣除冲正</small></div><p>积分以 0.0001 分为最小单位。企业空间余额由企业成员共享，实际调用受后续配额规则约束。</p></section>"
        '<section><h2>积分流水</h2><div class="table-wrap"><table class="responsive"><thead><tr>'
        "<th>时间</th><th>类型</th><th>变动</th><th>来源</th></tr></thead>"
        f"<tbody>{rows or '<tr><td colspan=4>暂无积分流水</td></tr>'}</tbody></table></div>{next_page}</section>"
    )
    navigation = group(
        "个人账号",
        nav_item("/account", "账号设置", "account")
        + nav_item("/account/credits", "积分与账本", "audit", True)
        + nav_item("/account/orders", "购买与订单", "products")
        + nav_item("/join", "接受企业邀请", "invitations"),
    )
    if "platform.tenants.manage" in context.platform_permissions:
        navigation += menu(OPS, "/ops", "", {"平台运营": tuple(OPS)})
    for member in context.memberships:
        if "tenant.departments.manage" in member.permissions:
            root = f"/enterprise/{member.tenant_id}"
            navigation += menu(
                ENTERPRISE,
                root,
                "",
                {
                    "企业管理": ("departments", "members", "invitations"),
                    "模型与资源": (
                        "models",
                        "skills",
                        "connectors",
                        "agents",
                        "releases",
                    ),
                },
            )
    return layout(
        "积分与账本",
        content,
        navigation,
        root="/account",
        context="积分账户",
        area="个人账号",
        email=email,
        description="查看个人积分和可访问企业共享池的余额与不可覆盖流水。",
    )
