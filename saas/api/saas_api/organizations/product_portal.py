"""Operator product catalog pages with draft and publication kept separate."""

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
from ..credits import units_to_points
from ..errors import ApiError
from ..organizations.management import require_operator
from ..product_models import PlatformProduct
from ..products import (
    ProductChange,
    disable_product,
    list_products,
    publish_product,
    save_draft,
)
from .console import empty, icon, metrics, shell
from .portal import problem

ROOT = "/ops/products"
STATUS = {
    "draft": ("草稿", "pending"),
    "published": ("已上架", "active"),
    "disabled": ("已下架", "inactive"),
    "retired": ("已替换", "inactive"),
}
KINDS = {"monthly_membership": "月会员", "credit_pack": "积分包"}
AUDIENCES = {"personal": "个人", "enterprise": "企业", "both": "个人与企业"}
PRODUCT_ERRORS = {
    "invalid_product": "请核对商品类型、售价、积分、有效天数与币种格式。",
    "product_changed": "商品已在其他窗口更新，请刷新后重新提交。",
    "product_sku_exists": "该 SKU 已有历史版本，请在商品行中创建新版本。",
    "product_sku_immutable": "SKU 创建后不能修改。",
    "product_draft_exists": "该商品已有待发布草稿，请打开商品列表中的草稿继续编辑。",
    "product_not_draft": "只有草稿可以发布。",
    "product_not_published": "只有已上架的商品可以下架。",
    "product_not_revisable": "当前商品状态不允许创建新版本。",
    "product_not_found": "找不到这个商品版本。",
    "invalid_browser_request": "表单已失效，请重新打开商品页面。",
}


def _account(auth: AuthService, request: Request):
    return auth.account(request.cookies.get(SESSION_COOKIE, ""), client="web")


def _failure(exc: ApiError):
    if exc.status in (401, 403):
        return problem(exc, target="products")
    message = PRODUCT_ERRORS.get(exc.code, "商品操作未完成，请刷新后重试。")
    return shell(
        "套餐与积分包",
        f'<p role="alert">{escape(message)}</p><a class="button" href="{ROOT}">返回商品目录</a>',
        exc.status,
        active="products",
        description="管理平台商品的草稿、发布状态与版本记录。",
    )


def _select(name: str, label: str, choices: dict[str, str], value: str) -> str:
    options = "".join(
        f'<option value="{key}"{" selected" if key == value else ""}>{label}</option>'
        for key, label in choices.items()
    )
    return f'<label>{label}<select name="{name}" required>{options}</select></label>'


def _points_text(units: int) -> str:
    value = units_to_points(units)
    return format(value.normalize(), "f") if value else "0"


def _form_fields(product: PlatformProduct | None, values: dict | None = None) -> str:
    values = values or {}
    product_values = {}
    if product is not None:
        product_values = {
            "credit_points": _points_text(product.credit_units),
            "gift_points": _points_text(product.gift_units),
        }

    def value(key: str, fallback: str = "") -> str:
        stored = product_values.get(key, getattr(product, key, fallback))
        return str(values.get(key, stored))

    identity = ""
    if product:
        identity = field("revision", "", "hidden", value("revision"))
    sku = field("sku", "商品 SKU", value=value("sku", ""), autocomplete="off")
    if product:
        sku = f'<label>商品 SKU<input name="sku" value="{escape(product.sku)}" readonly required></label>'
    kind = _select("kind", "商品类型", KINDS, value("kind", "credit_pack"))
    audience = _select("audience", "适用账户", AUDIENCES, value("audience", "personal"))
    return identity + (
        '<div class="product-grid">'
        + sku
        + field("name", "展示名称", value=value("name"))
        + kind
        + audience
        + field(
            "currency",
            "币种（ISO 4217）",
            value=value("currency", "CNY"),
            autocomplete="off",
        )
        + '<label>价格<input name="price_amount" type="number" min="0.0001" step="0.0001" value="'
        + escape(value("price_amount", ""))
        + '" required></label>'
        + '<label>积分包内积分<input name="credit_points" type="number" min="0" step="0.0001" value="'
        + escape(value("credit_points", "0"))
        + '" required></label>'
        + '<label>赠送积分<input name="gift_points" type="number" min="0" step="0.0001" value="'
        + escape(value("gift_points", "0"))
        + '" required></label>'
        + '<label>有效期（天）<input name="duration_days" type="number" min="1" max="3650" step="1" value="'
        + escape(value("duration_days", "30"))
        + '" required></label>'
        + "</div>"
        + '<label>权益说明<textarea name="description" rows="2" maxlength="1000">'
        + escape(value("description"))
        + "</textarea></label>"
    )


def _product_form(
    action: str,
    csrf: str,
    product: PlatformProduct | None,
    *,
    values: dict | None = None,
    error: str = "",
) -> str:
    heading = (
        "编辑商品草稿"
        if product and product.status == "draft"
        else ("创建商品新版本" if product else "创建商品草稿")
    )
    note = '<p class="quiet">SKU 用 2 至 64 位小写字母、数字、点、短横线或下划线，首尾为字母或数字。创建后不可修改。</p>'
    if product and product.status != "draft":
        note = '<p class="quiet">当前上架版本保持不变。保存后先生成新草稿，发布后再替换当前版本。</p>'
    alert = f'<p class="notice" role="alert">{escape(error)}</p>' if error else ""
    return (
        '<section class="product-editor" id="editor">'
        f"<h2>{heading}</h2>{note}{alert}"
        '<p class="quiet">积分包请填写包内积分，可另赠积分。月会员请将包内积分填为 0，赠送积分填写每月额度。</p>'
        + form(action, csrf, _form_fields(product, values), "保存草稿")
        + "</section>"
    )


def _product_row(product: PlatformProduct, csrf: str) -> str:
    status, tone = STATUS[product.status]
    points_value = _points_text(
        product.gift_units
        if product.kind == "monthly_membership"
        else product.credit_units
    )
    gift = _points_text(product.gift_units)
    points_label = "月赠" if product.kind == "monthly_membership" else "包内"
    label = "编辑草稿" if product.status == "draft" else "创建新版本"
    actions = f'<a class="button" href="{ROOT}/{product.id}/edit">{label}</a>'
    controls = field("revision", "", "hidden", str(product.revision))
    if product.status == "draft":
        actions += form(f"{ROOT}/{product.id}/publish", csrf, controls, "发布")
    elif product.status == "published":
        actions += form(f"{ROOT}/{product.id}/disable", csrf, controls, "下架")
    return (
        f"<tr><td><strong>{escape(product.name)}</strong><code>{escape(product.sku)} · v{product.version}</code>"
        f'<span class="quiet">{escape(product.description)}</span></td>'
        f'<td>{KINDS[product.kind]}<br><span class="quiet">{AUDIENCES[product.audience]}</span></td>'
        f"<td>{escape(product.currency)} {escape(format(product.price_amount, 'f'))}</td>"
        f"<td>{escape(points_label)} {escape(points_value)} 积分"
        + (
            f'<br><span class="quiet">赠送 {escape(gift)} 积分</span>'
            if product.kind == "credit_pack" and product.gift_units
            else ""
        )
        + f'<br><span class="quiet">{product.duration_days} 天</span></td>'
        f'<td><span class="badge {tone}">{status}</span><span class="quiet">修订 {product.revision}</span></td>'
        f'<td><div class="inline-actions">{actions}</div></td></tr>'
    )


def _index_page(actor, csrf: str, products: list[PlatformProduct]):
    published = sum(item.status == "published" for item in products)
    drafts = sum(item.status == "draft" for item in products)
    rows = "".join(_product_row(item, csrf) for item in products)
    if not rows:
        rows = (
            '<tr><td colspan="6">'
            + empty(
                "active",
                "还没有商品",
                "创建积分包或月会员草稿，检查权益与价格后再发布。",
            )
            + "</td></tr>"
        )
    table = (
        '<div class="table-wrap"><table class="catalog"><thead><tr><th>商品与版本</th><th>类型与适用范围</th>'
        "<th>固定售价</th><th>积分与期限</th><th>发布状态</th><th>操作</th></tr></thead>"
        f"<tbody>{rows}</tbody></table></div>"
    )
    description = "管理个人与企业可购买的商品。草稿仅运营可见，发布新版本后将替换同一 SKU 的在售版本。"
    response = shell(
        "套餐与积分包",
        metrics(
            ("active", "当前上架", published),
            ("pause", "待发布草稿", drafts),
            ("products", "版本记录", len(products)),
        )
        + '<section aria-label="平台商品"><div class="row"><h2>商品版本</h2>'
        + f'<a class="button" href="#editor">{icon("plus")} 新建商品</a></div>{table}</section>'
        + _product_form(ROOT, csrf, None),
        active="products",
        description=description,
        email=actor.email,
    )
    return response


def product_portal_routes(auth: AuthService) -> APIRouter:
    router = APIRouter(prefix=ROOT, include_in_schema=False)

    @router.get("")
    def index(request: Request):
        try:
            actor = _account(auth, request)
            csrf = request.cookies.get(BROWSER_COOKIE) or token_urlsafe(32)
            with auth.sessions() as db:
                require_operator(db, actor.id)
                products = list_products(db)
                response = _index_page(actor, csrf, products)
            browser_cookie(response, request, csrf)
            return response
        except ApiError as exc:
            return _failure(exc)

    @router.get("/{product_id}/edit")
    def edit(request: Request, product_id: UUID):
        try:
            actor = _account(auth, request)
            csrf = request.cookies.get(BROWSER_COOKIE) or token_urlsafe(32)
            with auth.sessions() as db:
                require_operator(db, actor.id)
                product = db.get(PlatformProduct, product_id)
                if product is None:
                    raise ApiError(404, "product_not_found", "找不到这个商品版本。")
                response = shell(
                    "编辑商品",
                    f'<a href="{ROOT}" class="button">返回商品列表</a>'
                    + _product_form(f"{ROOT}/{product.id}", csrf, product),
                    active="products",
                    description="修改草稿不会影响已发布商品。编辑已发布商品时，会生成一个新的草稿版本。",
                    email=actor.email,
                )
            browser_cookie(response, request, csrf)
            return response
        except ApiError as exc:
            return _failure(exc)

    def rejected(request, actor, product_id, values, exc):
        if exc.code not in PRODUCT_ERRORS or exc.status not in (409, 422):
            return _failure(exc)
        csrf = request.cookies[BROWSER_COOKIE]
        with auth.sessions() as db:
            require_operator(db, actor.id)
            product = db.get(PlatformProduct, product_id) if product_id else None
            if product_id and not product:
                return _failure(
                    ApiError(404, "product_not_found", "找不到这个商品版本。")
                )
            comparison = ""
            if product and exc.code == "product_changed":
                comparison = (
                    '<section><h2>服务器当前版本</h2><div class="table-wrap"><table><tbody>'
                    + _product_row(product, csrf)
                    + "</tbody></table></div><p>下方保留了你的输入。请复制所需内容后打开最新版本。</p></section>"
                )
            detail = _product_form(
                ROOT if product_id is None else f"{ROOT}/{product_id}",
                csrf,
                product,
                values=values,
                error=PRODUCT_ERRORS[exc.code],
            )
        return shell(
            "检查商品信息",
            f'<a class="button" href="{ROOT}">返回商品列表</a>' + comparison + detail,
            exc.status,
            active="products",
            email=actor.email,
            description="价格和积分分开保存，最多保留四位小数。",
        )

    def change(request: Request, values: dict[str, str], product_id: UUID | None):
        actor = _account(auth, request)
        try:
            body = ProductChange.model_validate(values)
            with auth.sessions.begin() as db:
                product = save_draft(
                    db, actor.id, request.state.request_id, product_id, body
                )
                saved_id = product.id
        except ValidationError:
            return rejected(
                request,
                actor,
                product_id,
                values,
                ApiError(422, "invalid_product", PRODUCT_ERRORS["invalid_product"]),
            )
        except ApiError as exc:
            return rejected(request, actor, product_id, values, exc)
        return RedirectResponse(
            f"{ROOT}/{saved_id}/edit", status_code=303, headers=HEADERS
        )

    @router.post("")
    async def create(request: Request):
        try:
            return await run_in_threadpool(
                change, request, await posted(request, limit=20), None
            )
        except ApiError as exc:
            return _failure(exc)

    @router.post("/{product_id}")
    async def update(request: Request, product_id: UUID):
        try:
            return await run_in_threadpool(
                change, request, await posted(request, limit=20), product_id
            )
        except ApiError as exc:
            return _failure(exc)

    def set_state(
        request: Request, product_id: UUID, values: dict[str, str], *, publish: bool
    ):
        actor = _account(auth, request)
        try:
            revision = int(values.get("revision", ""))
        except ValueError:
            raise ApiError(422, "invalid_product", "请刷新页面后重试。") from None
        with auth.sessions.begin() as db:
            action = publish_product if publish else disable_product
            action(db, actor.id, request.state.request_id, product_id, revision)
        return RedirectResponse(ROOT, status_code=303, headers=HEADERS)

    @router.post("/{product_id}/publish")
    async def publish(request: Request, product_id: UUID):
        try:
            return await run_in_threadpool(
                set_state, request, product_id, await posted(request), publish=True
            )
        except ApiError as exc:
            return _failure(exc)

    @router.post("/{product_id}/disable")
    async def disable(request: Request, product_id: UUID):
        try:
            return await run_in_threadpool(
                set_state, request, product_id, await posted(request), publish=False
            )
        except ApiError as exc:
            return _failure(exc)

    return router
