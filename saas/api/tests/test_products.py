from collections import Counter
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from saas_api.organizations.models import AuditEvent
from saas_api.product_models import PlatformProduct
from test_auth import credentials
from test_invitations import hidden


def web_login(client, email):
    login = client.get("/account/login")
    return client.post(
        "/account/login", data={**credentials(email), "csrf": hidden(login, "csrf")}
    )


def product_values(**overrides):
    return {
        "sku": "starter-pack",
        "kind": "credit_pack",
        "audience": "both",
        "name": "入门积分包",
        "description": "可用于个人或企业空间。",
        "currency": "CNY",
        "price_amount": "9.9000",
        "credit_points": "100.2500",
        "gift_points": "10.5000",
        "duration_days": "90",
        **overrides,
    }


def test_operator_product_catalog_versions_and_audit(auth_client, organization):
    client = auth_client
    engine, accounts, *_ = organization

    unauthenticated = client.get("/ops/products", follow_redirects=False)
    assert unauthenticated.status_code == 303
    assert unauthenticated.headers["location"] == "/account/login?next=products"
    assert client.get("/account/login?next=products").status_code == 200

    assert web_login(client, "admin@example.com").status_code == 200
    assert client.get("/ops/products").status_code == 403
    assert web_login(client, "operator@example.com").status_code == 200

    catalog = client.get("/ops/products")
    assert catalog.status_code == 200
    assert "套餐与积分包" in catalog.text
    assert "商品 SKU" in catalog.text and 'step="0.0001"' in catalog.text
    assert 'href="/ops/products"' in catalog.text
    csrf = hidden(catalog, "csrf")
    created = client.post(
        "/ops/products", data={**product_values(), "csrf": csrf}, follow_redirects=False
    )
    assert created.status_code == 303
    first_id = UUID(created.headers["location"].split("/")[-2])

    first_form = client.get(created.headers["location"])
    assert 'name="revision" type="hidden" value="1"' in first_form.text
    assert (
        'name="credit_points" type="number" min="0" step="0.0001" value="100.25"'
        in first_form.text
    )
    assert (
        'name="gift_points" type="number" min="0" step="0.0001" value="10.5"'
        in first_form.text
    )
    assert (
        client.post(
            f"/ops/products/{first_id}/publish",
            data={"csrf": hidden(first_form, "csrf"), "revision": "1"},
            follow_redirects=False,
        ).status_code
        == 303
    )

    published_page = client.get("/ops/products")
    assert "待发布草稿" in published_page.text
    assert "CNY 9.9000" in published_page.text
    assert "包内 100.25 积分" in published_page.text
    assert "赠送 10.5 积分" in published_page.text

    edit_source = client.get(f"/ops/products/{first_id}/edit")
    assert (
        'name="credit_points" type="number" min="0" step="0.0001" value="100.25"'
        in edit_source.text
    )
    revision_data = product_values(name="入门积分包改版", revision="2")
    revision_data["csrf"] = hidden(edit_source, "csrf")
    drafted = client.post(
        f"/ops/products/{first_id}", data=revision_data, follow_redirects=False
    )
    assert drafted.status_code == 303
    second_id = UUID(drafted.headers["location"].split("/")[-2])

    stale_source = client.post(f"/ops/products/{first_id}", data=revision_data)
    assert stale_source.status_code == 409
    assert "已有待发布草稿" in stale_source.text

    second_form = client.get(f"/ops/products/{second_id}/edit")
    assert 'name="revision" type="hidden" value="1"' in second_form.text
    updated = product_values(
        name="入门积分包 v2", revision="1", csrf=hidden(second_form, "csrf")
    )
    saved = client.post(
        f"/ops/products/{second_id}", data=updated, follow_redirects=False
    )
    assert saved.status_code == 303
    second_form = client.get(saved.headers["location"])
    assert 'name="revision" type="hidden" value="2"' in second_form.text
    assert (
        client.post(
            f"/ops/products/{second_id}/publish",
            data={"csrf": hidden(second_form, "csrf"), "revision": "2"},
            follow_redirects=False,
        ).status_code
        == 303
    )

    with Session(engine) as db:
        first = db.get(PlatformProduct, first_id)
        second = db.get(PlatformProduct, second_id)
        assert first and first.status == "retired" and first.version == 1
        assert second and second.status == "published" and second.version == 2
        assert second.credit_units == 1_002_500 and second.gift_units == 105_000
        assert second.created_by == UUID(accounts["operator"]["id"])
        assert Counter(
            db.scalars(
                select(AuditEvent.action).where(AuditEvent.action.like("product.%"))
            )
        ) == Counter(
            {
                "product.created": 1,
                "product.published": 2,
                "product.revised": 1,
                "product.draft_updated": 1,
            }
        )

    second_form = client.get(f"/ops/products/{second_id}/edit")
    current_revision = hidden(second_form, "revision")
    assert (
        client.post(
            f"/ops/products/{second_id}/disable",
            data={"csrf": hidden(second_form, "csrf"), "revision": current_revision},
            follow_redirects=False,
        ).status_code
        == 303
    )
    assert "已下架" in client.get("/ops/products").text


def test_product_validation_csrf_and_stale_revisions(auth_client, organization):
    client = auth_client
    engine, *_ = organization
    web_login(client, "operator@example.com")
    page = client.get("/ops/products")
    csrf = hidden(page, "csrf")

    invalid_membership = product_values(
        sku="monthly-plan",
        kind="monthly_membership",
        credit_points="1",
        gift_points="0",
    )
    rejected = client.post("/ops/products", data={**invalid_membership, "csrf": csrf})
    assert rejected.status_code == 422
    assert "请核对商品类型" in rejected.text
    assert (
        client.post(
            "/ops/products", data={**product_values(), "csrf": "wrong"}
        ).status_code
        == 403
    )

    created = client.post(
        "/ops/products", data={**product_values(), "csrf": csrf}, follow_redirects=False
    )
    product_id = UUID(created.headers["location"].split("/")[-2])
    duplicate = client.post("/ops/products", data={**product_values(), "csrf": csrf})
    assert duplicate.status_code == 409
    assert "SKU 已有历史版本" in duplicate.text

    form = client.get(created.headers["location"])
    assert (
        client.post(
            f"/ops/products/{product_id}/publish",
            data={"csrf": hidden(form, "csrf"), "revision": "1"},
            follow_redirects=False,
        ).status_code
        == 303
    )
    stale = client.post(
        f"/ops/products/{product_id}/disable",
        data={"csrf": hidden(form, "csrf"), "revision": "1"},
    )
    assert stale.status_code == 409
    assert "其他窗口更新" in stale.text
    with Session(engine) as db:
        product = db.get(PlatformProduct, product_id)
        assert product and product.status == "published" and product.revision == 2


def test_monthly_membership_product_rules(auth_client, organization):
    client = auth_client
    engine, *_ = organization
    web_login(client, "operator@example.com")
    page = client.get("/ops/products")
    values = product_values(
        sku="monthly-standard",
        kind="monthly_membership",
        audience="personal",
        name="標準月會員",
        credit_points="0",
        gift_points="300",
        duration_days="30",
    )
    created = client.post(
        "/ops/products",
        data={**values, "csrf": hidden(page, "csrf")},
        follow_redirects=False,
    )
    assert created.status_code == 303
    product_id = UUID(created.headers["location"].split("/")[-2])
    rendered = client.get("/ops/products")
    assert "月赠 300 积分" in rendered.text
    assert "包内 0" not in rendered.text
    with Session(engine) as db:
        product = db.get(PlatformProduct, product_id)
        assert product and product.credit_units == 0 and product.gift_units == 3_000_000


def test_concurrent_creation_and_conflict_form(auth_client, organization):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from saas_api.errors import ApiError
    from saas_api.products import ProductChange, save_draft

    engine, accounts, *_ = organization
    gate = Barrier(2)

    def create(_):
        body = ProductChange.model_validate(product_values(name='A & B "Plus"'))
        with Session(engine) as db, db.begin():
            gate.wait(timeout=10)
            try:
                return save_draft(
                    db, UUID(accounts["operator"]["id"]), "request", None, body
                ).id
            except ApiError as exc:
                assert exc.status == 409 and exc.code == "product_sku_exists"
                return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        ids = list(pool.map(create, range(2)))
    assert ids.count(None) == 1
    path = f"/ops/products/{next(i for i in ids if i)}"
    web_login(auth_client, "operator@example.com")
    edit = auth_client.get(path + "/edit")
    assert 'value="A &amp; B &quot;Plus&quot;"' in edit.text
    assert 'name="sku" value="starter-pack" readonly' in edit.text
    data = product_values(name="服务器保存", revision="1", csrf=hidden(edit, "csrf"))
    assert auth_client.post(path, data=data, follow_redirects=False).status_code == 303
    conflict = auth_client.post(path, data={**data, "name": "我的 & 修改"})
    assert conflict.status_code == 409
    assert "服务器保存" in conflict.text and 'value="我的 &amp; 修改"' in conflict.text
    assert 'name="revision" type="hidden" value="1"' in conflict.text
    with Session(engine) as db:
        assert len(db.scalars(select(PlatformProduct)).all()) == 1
        assert (
            len(
                db.scalars(
                    select(AuditEvent).where(AuditEvent.action == "product.created")
                ).all()
            )
            == 1
        )
