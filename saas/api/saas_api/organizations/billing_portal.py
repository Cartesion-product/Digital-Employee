"""Tenant-scoped purchases and ledger-backed usage in the enterprise console."""

from html import escape
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import ValidationError

from ..auth.browser import SESSION_COOKIE
from ..auth.service import AuthService
from ..credits import balance, units_to_points
from ..errors import ApiError
from ..purchases import purchase_summary
from ..quotas import quota_directory
from .call_portal import BILLING
from .console import empty, metrics, shell
from .enterprise import enterprise_problem
from .order_portal import MEMBERSHIP_STATES, _history, _path
from .usage import UsageFilters, usage_report


def _points(units):
    return format(units_to_points(units).normalize(), ",f")


def _lots(lots):
    names = {"purchase_package": "积分包", "purchase_gift": "购买赠分", "membership_gift": "会员赠分"}
    if not lots:
        return empty("quota", "暂无积分批次", "积分到账后可在这里查看剩余数量与有效期。")
    rows = ""
    for lot in lots:
        expiry = lot.expires_at.strftime("%Y-%m-%d %H:%M") if lot.expires_at else "长期有效"
        rows += (
            f"<tr><td>{names.get(lot.source_type, '其他入账')}</td><td>{lot.created_at:%Y-%m-%d %H:%M}</td>"
            f"<td>{_points(lot.original_units)}</td><td>{_points(lot.remaining_units)}</td>"
            f"<td>{expiry}{' · 已过期' if lot.expired else ''}</td></tr>"
        )
    return _table(["来源", "到账时间 UTC", "入账积分", "剩余积分", "有效期 UTC"], rows)


def _table(labels, rows):
    titles = "".join(f'<th scope="col">{label}</th>' for label in labels)
    return f'<div class="table-wrap"><table><thead><tr>{titles}</tr></thead><tbody>{rows}</tbody></table></div>'


def _wallet(summary, pool):
    membership = summary.membership
    plan = "尚未开通会员"
    if membership:
        plan = (
            f"{escape(membership.product_sku)} · {MEMBERSHIP_STATES[membership.status]} · "
            f"有效期至 {membership.current_period_end:%Y-%m-%d %H:%M} UTC"
        )
    return (
        metrics(
            ("quota", "共享池可用积分", units_to_points(pool.available_units)),
            ("calls", "在途预占", units_to_points(pool.reserved_units)),
            ("products", "账户余额", units_to_points(pool.balance_units)),
        )
        + '<section><div class="row"><div><h2>企业会员</h2>'
        + f'<p>{plan}</p><p class="quiet">受益账户为 {escape(summary.beneficiary)} 的企业共享池。</p></div>'
        + f'<a class="button" href="{_path(summary.tenant_id)}">选购会员与积分包</a></div></section>'
        + '<section><h2>积分批次</h2><p class="quiet">最近 50 批，剩余积分包含仍在预占的部分。</p>'
        + _lots(summary.lots)
        + "</section><section><h2>我的企业订单</h2>"
        + _history((order, "") for order in summary.orders)
        + "</section>"
    )


def _choice(scopes, kind, field, label, selected):
    options = '<option value="">全部</option>'
    for scope in scopes:
        if scope.scope_type == kind:
            mark = " selected" if scope.scope_id == selected else ""
            options += f'<option value="{scope.scope_id}"{mark}>{escape(scope.name)}</option>'
    return f'<label>{label}<select name="{field}">{options}</select></label>'


def _form(directory, filters, path):
    return (
        '<form class="usage-filters" method="get">'
        f'<label>开始日期 UTC<input type="date" name="start" value="{filters.start or ""}"></label>'
        f'<label>结束日期 UTC<input type="date" name="end" value="{filters.end or ""}"></label>'
        + _choice(directory.scopes, "department", "department_id", "部门", filters.department_id)
        + _choice(directory.scopes, "employee", "membership_id", "员工", filters.membership_id)
        + f'<label>模型标识<input name="model" value="{escape(filters.model or "")}" maxlength="100"></label>'
        + f'<label>任务编号<input name="task_id" value="{filters.task_id or ""}"></label>'
        + f'<div class="inline-actions"><button>筛选</button><a href="{path}">重置</a></div></form>'
    )


def _groups(report, directory):
    remaining = {(s.scope_type, s.scope_id): s.available_units for s in directory.scopes}

    def available(kind, key):
        if (kind, key) not in remaining:
            return "—"
        value = remaining[kind, key]
        return "不限" if value is None else _points(value)

    rows = "".join(
        f"<tr><td>{escape(item.department)}</td><td>{escape(item.employee or str(item.membership_id))}</td>"
        f"<td>{item.calls}</td><td>{_points(item.spent_units)}</td><td>{_points(item.reserved_units)}</td>"
        f'<td>{available("department", item.department_id)}</td><td>{available("employee", item.membership_id)}</td></tr>'
        for item in report.groups
    )
    return _table(["部门", "员工", "调用", "已扣积分", "在途预占", "部门本月剩余", "员工本月剩余"], rows)


def _details(report, filters):
    rows = "".join(
        f"<tr><td>{item.started_at:%Y-%m-%d %H:%M:%S}</td>"
        f"<td>{escape(item.department)}<code>{escape(item.employee or str(item.membership_id))}</code></td>"
        f"<td>{escape(item.model)}<code>{item.task_id}</code></td>"
        f"<td>{escape(BILLING.get(item.billing_state, item.billing_state))}</td>"
        f"<td>{_points(item.reserved_units)}</td><td>{_points(item.spent_units)}</td></tr>"
        for item in report.items
    )
    pager = ""
    for page, label in ((report.page - 1, "上一页"), (report.page + 1, "下一页")):
        if 1 <= page <= report.pages:
            query = urlencode({**filters.model_dump(exclude_none=True), "page": page})
            pager += f'<a href="?{escape(query)}">{label}</a>'
    return (
        _table(["开始时间 UTC", "部门 / 员工", "模型 / 任务编号", "结算状态", "在途预占", "已扣积分"], rows)
        + f'<div class="inline-actions">第 {report.page} / {report.pages} 页 {pager}</div>'
    )


def _usage(report, directory, filters, path):
    summary = metrics(
        ("calls", "模型调用", report.calls),
        ("quota", "实际扣除积分", units_to_points(report.spent_units)),
        ("models", "在途预占", units_to_points(report.reserved_units)),
    )
    head = _form(directory, filters, path) + summary
    if not report.calls:
        return head + empty("calls", "暂无匹配的模型调用", "可调整筛选条件，或在企业空间发起一次模型调用。")
    return (
        head
        + '<section><div class="row"><h2>部门与员工</h2>'
        + f'<a href="/enterprise/{directory.tenant_id}/limits">管理本月额度</a></div>'
        + '<p class="quiet">用量按调用时的归属统计。剩余额度按当前 UTC 自然月计算，不受筛选日期影响。</p>'
        + _groups(report, directory)
        + "</section><section><h2>调用明细</h2>"
        + _details(report, filters)
        + "</section>"
    )


def enterprise_billing_routes(auth: AuthService) -> APIRouter:
    router = APIRouter(prefix="/enterprise", include_in_schema=False)

    @router.get("/{tenant_id}/billing")
    def wallet(request: Request, tenant_id: UUID):
        try:
            actor = auth.account(request.cookies.get(SESSION_COOKIE, ""), client="web")
            with auth.sessions() as db:
                summary = purchase_summary(db, actor, tenant_id)
                pool = balance(db, actor, tenant_id)
        except ApiError as exc:
            return enterprise_problem(tenant_id, exc, "/account", "返回账号")
        return shell(
            "会员与积分", _wallet(summary, pool),
            tenant_id=tenant_id, tenant_name=summary.beneficiary,
            email=actor.email, active="billing",
            description="查看企业共享池、会员期限和已购权益。支付和积分到账分别显示。",
        )

    @router.get("/{tenant_id}/usage")
    def usage(request: Request, tenant_id: UUID):
        path = f"/enterprise/{tenant_id}/usage"
        try:
            actor = auth.account(request.cookies.get(SESSION_COOKIE, ""), client="web")
            with auth.sessions() as db:
                directory = quota_directory(db, tenant_id, actor.id)
                filters = UsageFilters.model_validate({k: v.strip() for k, v in request.query_params.items() if v.strip()})
                report = usage_report(db, tenant_id, actor.id, filters)
        except ValidationError:
            return shell("筛选条件无效", f'<p role="alert">请检查起止日期和编号。</p><a href="{path}">重置筛选</a>',
                         422, tenant_id=tenant_id, active="usage")
        except ApiError as exc:
            return enterprise_problem(tenant_id, exc, "/account", "返回账号")
        return shell(
            "用量分析", _usage(report, directory, filters, path),
            tenant_id=tenant_id, tenant_name=report.tenant_name, email=actor.email, active="usage",
            description="按调用开始时间筛选。实际扣分来自共享池的消费流水，待核对的预占单独列示。",
        )

    return router
