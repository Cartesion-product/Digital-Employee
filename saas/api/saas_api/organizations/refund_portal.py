"""Server rendered operator queue for manual purchase refund reviews."""

from html import escape
from secrets import token_urlsafe
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from ..auth.browser import (
    BROWSER_COOKIE,
    HEADERS,
    SESSION_COOKIE,
    browser_cookie,
    field,
    form,
    posted,
)
from ..auth.service import AuthService
from ..errors import ApiError
from ..refunds import (
    RefundResolutionRequest,
    RefundReviewRequest,
    list_reviews,
    open_review,
    resolve_review,
)
from .console import badge, empty, icon, metrics, shell
from .portal import more, problem

ROOT = "/ops/refunds"
STATUS = {
    "review": ("待人工核对", "pending"),
    "credits_reversed": ("积分已冲正", "active"),
    "rejected": ("已驳回", "inactive"),
}


def _account(auth: AuthService, request: Request):
    return auth.account(request.cookies.get(SESSION_COOKIE, ""), client="web")


def _failure(exc: ApiError):
    if exc.status in (401, 403):
        return problem(exc, target="refunds")
    messages = {
        "order_not_found": "找不到这笔订单。",
        "refund_order_not_paid": "只有已确认支付的订单可以进入退款核对。",
        "refund_currency_mismatch": "退款币种必须与订单币种一致。",
        "refund_amount_exceeds_order": "退款金额不能超过订单金额。",
        "refund_external_conflict": "渠道退款编号已经用于另一笔退款记录。",
        "refund_review_not_found": "找不到退款核对记录。",
        "refund_review_already_resolved": "退款核对记录已经完成，不能重复处理。",
        "refund_order_already_reversed": "这笔订单已经完成积分冲正。",
        "partial_refund_requires_review": "部分退款只能保留人工核对状态，系统不会自动撤销积分。",
        "membership_refund_requires_review": "会员退款需要人工核对，系统不会自动撤销会员或周期赠分。",
        "refund_fulfillment_inconsistent": "发放数据无法确认完整，系统不会自动撤销积分。",
        "credit_already_consumed": "积分批次已经消费、预占或无法完整冲正。",
    }
    return shell(
        "退款核对未完成",
        f'<p role="alert">{escape(messages.get(exc.code, exc.message))}</p>'
        f'<p><a class="button" href="{ROOT}">返回退款核对</a></p>',
        exc.status,
        active="refunds",
        description="保留外部退款凭据与积分处理结果，避免误称已完成渠道退款。",
    )


def _review_form(csrf: str) -> str:
    return (
        '<section class="panel"><h2>登记退款核对</h2>'
        "<p>此操作只登记渠道退款信息，不会向支付渠道发起退款。确认前不会自动撤回积分。</p>"
        + form(
            ROOT,
            csrf,
            field("order_id", "订单编号", autocomplete="off")
            + field("channel", "渠道标识", value="manual")
            + field("external_refund_id", "渠道退款编号", autocomplete="off")
            + '<div class="product-grid">'
            + '<label>退款金额<input name="refund_amount" type="number" min="0.0001" step="0.0001" required></label>'
            + field("currency", "币种", value="CNY")
            + "</div>"
            + '<label>退款原因<textarea name="reason" rows="2" maxlength="300" required></textarea></label>',
            "登记待核对",
        )
        + "</section>"
    )


def _resolve_forms(review_id: UUID, csrf: str) -> str:
    confirm = form(
        f"{ROOT}/{review_id}/resolve",
        csrf,
        field("action", "", "hidden", "confirm")
        + field("reason", "确认说明", value="已由运营核实渠道全额退款"),
        "确认并冲正积分",
    )
    reject = form(
        f"{ROOT}/{review_id}/resolve",
        csrf,
        field("action", "", "hidden", "reject") + field("reason", "驳回说明"),
        "驳回核对",
    )
    return f'<div class="inline-actions">{confirm}{reject}</div>'


def _row(review, csrf: str) -> str:
    label, tone = STATUS[review.status]
    detail = (
        f'<br><span class="quiet">{escape(review.last_error)}</span>'
        if review.last_error else ""
    )
    action = (
        _resolve_forms(review.id, csrf)
        if review.status == "review"
        else escape(review.resolution_reason or "—")
    )
    return (
        "<tr>"
        f"<td><strong>{escape(review.channel)}</strong><code>{escape(review.external_refund_id)}</code>"
        f'<span class="quiet">{review.created_at:%Y-%m-%d %H:%M} UTC</span></td>'
        f'<td><a href="{ROOT}?order_id={review.order_id}"><code>{review.order_id}</code></a>'
        f'<span class="quiet">{escape(review.reason)}</span></td>'
        f"<td>{review.currency} {review.refund_amount:f}</td>"
        f'<td>{badge(label, tone)}<span class="quiet">尝试 {review.attempts}</span>'
        f"{detail}</td>"
        f"<td>{action}</td></tr>"
    )


def _page(actor, csrf, data, status_filter: str, order_id: UUID | None):
    rows = "".join(_row(review, csrf) for review in data.items)
    if not rows:
        rows = (
            '<tr><td colspan="5">'
            + empty(
                "audit",
                "没有匹配的退款核对",
                "登记外部退款编号后，运营人员可在这里逐笔处理。",
            )
            + "</td></tr>"
        )
    selected = status_filter or "all"
    options = "".join(
        f'<option value="{key}"{" selected" if key == selected else ""}>{label}</option>'
        for key, label in (
            ("all", "全部状态"),
            ("review", "待人工核对"),
            ("credits_reversed", "积分已冲正"),
            ("rejected", "已驳回"),
        )
    )
    filter_form = (
        f'<form class="search" action="{ROOT}"><label>状态<select name="status">{options}</select></label>'
        f'<label>订单编号<input name="order_id" value="{escape(str(order_id or ""), quote=True)}"></label>'
        '<button type="submit">筛选</button></form>'
    )
    table = (
        '<div class="table-wrap"><table><thead><tr><th>渠道凭据</th><th>订单与原因</th>'
        "<th>金额</th><th>状态</th><th>操作</th></tr></thead>"
        f"<tbody>{rows}</tbody></table></div>"
    )
    response = shell(
        "退款人工核对",
        metrics(
            (
                "audit",
                "当前待核对",
                sum(item.status == "review" for item in data.items),
            ),
            (
                "active",
                "本页积分已冲正",
                sum(item.status == "credits_reversed" for item in data.items),
            ),
            (
                "pause",
                "本页已驳回",
                sum(item.status == "rejected" for item in data.items),
            ),
        )
        + filter_form
        + f"<section><h2>{icon('audit')}退款核对队列</h2>{table}{more(ROOT, data.next_cursor, status=status_filter, order_id=order_id)}</section>"
        + _review_form(csrf),
        active="refunds",
        email=actor.email,
        description="先记录渠道退款事实，再按订单权益和积分批次状态人工决定是否冲正。",
    )
    return response


def refund_portal_routes(auth: AuthService) -> APIRouter:
    router = APIRouter(include_in_schema=False)

    @router.get(ROOT)
    def index(
        request: Request,
        status: str = "review",
        order_id: str = "",
        cursor: UUID | None = None,
    ):
        try:
            actor = _account(auth, request)
            target = UUID(order_id) if order_id else None
            status_filter = None if status in ("", "all") else status
            if status_filter not in (None, "review", "credits_reversed", "rejected"):
                raise ValueError
            csrf = request.cookies.get(BROWSER_COOKIE) or token_urlsafe(32)
            with auth.sessions() as db:
                data = list_reviews(db, actor.id, status_filter, target, cursor, 50)
            response = _page(actor, csrf, data, status_filter or "", target)
            browser_cookie(response, request, csrf)
            return response
        except ValueError:
            return _failure(
                ApiError(422, "invalid_request", "请输入有效的状态或订单编号。")
            )
        except ApiError as exc:
            return _failure(exc)

    def create(request: Request, values: dict[str, str]):
        actor = _account(auth, request)
        try:
            body = RefundReviewRequest.model_validate(values)
        except ValidationError as exc:
            raise ApiError(
                422, "invalid_request", "请填写完整的订单、渠道退款编号、金额和原因。"
            ) from exc
        with auth.sessions.begin() as db:
            open_review(db, actor.id, body, request.state.request_id)
        return RedirectResponse(ROOT, status_code=303, headers=HEADERS)

    @router.post(ROOT)
    async def create_page(request: Request):
        try:
            values = await posted(request, limit=10)
            return await run_in_threadpool(create, request, values)
        except ApiError as exc:
            return _failure(exc)

    def resolve(request: Request, review_id: UUID, values: dict[str, str]):
        actor = _account(auth, request)
        try:
            body = RefundResolutionRequest.model_validate(values)
        except ValidationError as exc:
            raise ApiError(422, "invalid_request", "请填写处理动作和说明。") from exc
        with auth.sessions.begin() as db:
            result = resolve_review(
                db, actor.id, review_id, body, request.state.request_id
            )
        if result.error:
            raise result.error
        return RedirectResponse(ROOT, status_code=303, headers=HEADERS)

    @router.post(ROOT + "/{review_id}/resolve")
    async def resolve_page(request: Request, review_id: UUID):
        try:
            return await run_in_threadpool(
                resolve, request, review_id, await posted(request)
            )
        except ApiError as exc:
            return _failure(exc)

    return router
