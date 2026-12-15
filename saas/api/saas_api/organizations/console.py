"""Shared server-rendered navigation and components for both management consoles."""

from html import escape
from uuid import UUID

from fastapi.responses import HTMLResponse

from ..auth.browser import BRAND, HEAD, HEADERS

ICONS = {
    "skills": "M3 5l5-2 8 2 5-2v16l-5 2-8-2-5 2zM8 3v16M16 5v16",
    "connectors": "M8 3v5m8-5v5M5 8h14v3a7 7 0 0 1-14 0zM12 18v4",
    "agents": "M4 6h16v14H4zM12 2v4M2 11v4m20-4v4M8 11v2m8-2v2M9 17h6",
    "models": "M12 2l10 5-10 5L2 7zM2 12l10 5 10-5M2 17l10 5 10-5",
    "tenants": "M3 21h18M5 21V4h10v17M15 9h4v12M9 8h2m-2 4h2m-2 4h2",
    "users": "M15 21v-2a5 5 0 0 0-5-5H7a5 5 0 0 0-5 5v2M12 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0M16 4q6 3 0 7m1 4q5 1 5 6",
    "audit": "M5 3h14v18H5zM9 8h6m-6 4h6m-6 4h3",
    "departments": "M9 3h6v5H9zM3 16h6v5H3zm12 0h6v5h-6zM12 8v4M6 16v-4h12v4",
    "invitations": "M3 5h18v14H3zM3 6l9 7 9-7",
    "account": "M16 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0M4 21a8 7 0 0 1 16 0",
    "active": "M21 12a9 9 0 1 1-9-9q2 0 4 1M8 11l4 4 9-10",
    "pause": "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M10 9v6m4-6v6",
    "plus": "M5 12h14M12 5v14",
}
OPS = {"tenants": ("企业管理", "tenants"), "users": ("账号管理", "users"), "models": ("模型管理", "models"), "audit": ("运营审计", "audit")}
ENTERPRISE = {
    "departments": ("部门管理", "departments"),
    "members": ("成员管理", "users"),
    "invitations": ("员工邀请", "invitations"),
    "models": ("模型权限", "models"),
    "skills": ("技能库", "skills"),
    "connectors": ("MCP 连接", "connectors"),
    "agents": ("助手模板", "agents"),
}


def icon(key: str) -> str:
    return (
        '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.7" '
        f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="{ICONS[key]}"/></svg>'
    )


def metrics(*items: tuple[str, str, int]) -> str:
    return '<dl class="metrics">' + "".join(
        f'<div><dt>{icon(symbol)}{label}</dt><dd>{number:,}</dd></div>' for symbol, label, number in items
    ) + "</dl>"


def badge(label: str, tone: str) -> str:
    return f'<span class="badge {tone}">{label}</span>'


def empty(symbol: str, title: str, hint: str) -> str:
    return f'<div class="empty">{icon(symbol)}<strong>{title}</strong><p>{hint}</p></div>'


def shell(
    title: str, content: str, status: int = 200, *, active: str = "", tenant_id: UUID | None = None,
    tenant_name: str = "", description: str = "", email: str = "",
) -> HTMLResponse:
    links = ENTERPRISE if tenant_id else OPS
    area = "企业管理" if tenant_id else "平台运营"
    root = f"/enterprise/{tenant_id}" if tenant_id else "/ops"
    navigation = ""
    for route, (label, symbol) in links.items():
        current = ' aria-current="page"' if route == active else ""
        navigation += f'<a href="{root}/{route}"{current}>{icon(symbol)}{label}</a>'
    context = escape(tenant_name) or area
    heading = escape(title)
    account = escape(email) or "我的账号"
    return HTMLResponse(
        HEAD + f'<title>{context} · {heading} · Zeroth AI</title><link rel="stylesheet" href="/ops/style.css">'
        f'</head><body><aside><a class="brand" href="{root}">{BRAND}</a>'
        f'<div class="scope">{icon("departments" if tenant_id else "tenants")}{area}</div>'
        f'<nav aria-label="主导航">{navigation}</nav><a class="profile" href="/account">{icon("account")}我的账号</a></aside>'
        f'<div class="workspace"><header><div>{context}<span>/</span><strong>{heading}</strong></div>'
        f'<a href="/account" aria-label="我的账号">{icon("account")}<span>{account}</span></a></header>'
        f'<main><div class="heading"><h1>{heading}</h1><p>{description}</p></div>{content}</main></div></body></html>',
        status_code=status, headers=HEADERS,
    )
