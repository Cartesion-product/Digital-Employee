"""M14 checks for exact arithmetic, isolated account ledgers and atomic replay."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import func, select, text
from sqlalchemy.exc import DatabaseError
from sqlalchemy.orm import Session

from saas_api.credits import grant_credits, points_to_units, reverse_grant
from saas_api.credits_models import CreditAccount, CreditLedgerEntry, CreditLot
from saas_api.database import database_engine
from saas_api.errors import ApiError
from test_invitations import signed_in


def _personal_account(engine, workspace_id):
    with Session(engine) as db:
        return db.scalar(
            select(CreditAccount).where(
                CreditAccount.personal_workspace_id == workspace_id
            )
        )


def _grant(engine, account_id, amount, source_key, idempotency_key, *, expires_at=None):
    with Session(engine) as db, db.begin():
        return grant_credits(
            db,
            account_id,
            Decimal(amount),
            source_type="test",
            source_key=source_key,
            idempotency_key=idempotency_key,
            expires_at=expires_at,
        ).id


def test_credit_units_reject_float_style_precision_and_invalid_amounts():
    assert points_to_units(Decimal("10.0001")) == 100001
    for invalid in (
        Decimal(0),
        Decimal(-1),
        Decimal("0.00001"),
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal(922337203685478),
    ):
        with pytest.raises(ValueError):
            points_to_units(invalid)


def test_credit_migration_backfills_existing_accounts_and_tracks_future_spaces(
    empty_database,
):
    api_dir = Path(__file__).resolve().parents[1]
    config = Config(str(api_dir / "alembic.ini"))
    command.upgrade(config, "0013_connector_authorizations")
    engine = database_engine(empty_database)
    existing_user, existing_space, existing_tenant = uuid4(), uuid4(), uuid4()
    with engine.begin() as connection:
        connection.execute(
            text("INSERT INTO users (id) VALUES (:id)"), {"id": existing_user}
        )
        connection.execute(
            text("INSERT INTO personal_workspaces (id, user_id) VALUES (:id, :user)"),
            {"id": existing_space, "user": existing_user},
        )
        connection.execute(
            text("INSERT INTO tenants (id, name) VALUES (:id, '既有企业')"),
            {"id": existing_tenant},
        )

    command.upgrade(config, "head")
    command.upgrade(config, "head")
    command.check(config)
    new_user, new_space, new_tenant = uuid4(), uuid4(), uuid4()
    with engine.begin() as connection:
        connection.execute(
            text("INSERT INTO users (id) VALUES (:id)"), {"id": new_user}
        )
        connection.execute(
            text("INSERT INTO personal_workspaces (id, user_id) VALUES (:id, :user)"),
            {"id": new_space, "user": new_user},
        )
        connection.execute(
            text("INSERT INTO tenants (id, name) VALUES (:id, '新企业')"),
            {"id": new_tenant},
        )
        rows = connection.execute(
            text(
                "SELECT personal_workspace_id, tenant_id FROM credit_accounts ORDER BY created_at, id"
            )
        ).all()
    assert (existing_space, None) in rows
    assert (None, existing_tenant) in rows
    assert (new_space, None) in rows
    assert (None, new_tenant) in rows


def test_balance_entries_are_isolated_and_visible_in_account_portal(
    auth_client, organization
):
    client = auth_client
    engine, accounts, tenant, beta, *_ = organization
    employee = signed_in(client, "employee@example.com")
    account = _personal_account(engine, accounts["employee"]["personal_workspace_id"])
    grant_id = _grant(engine, account.id, "12.5001", "personal-seed", "personal-seed")
    _grant(
        engine,
        account.id,
        "2",
        "expired-seed",
        "expired-seed",
        expires_at=datetime.now(UTC) - timedelta(days=1),
    )
    enterprise_account = None
    with Session(engine) as db:
        enterprise_account = db.scalar(
            select(CreditAccount).where(CreditAccount.tenant_id == tenant)
        )
    assert enterprise_account is not None
    _grant(
        engine, enterprise_account.id, "37.125", "enterprise-seed", "enterprise-seed"
    )

    personal = client.get("/api/v1/credits/balance", headers=employee)
    enterprise = client.get(
        f"/api/v1/credits/balance?tenant_id={tenant}", headers=employee
    )
    assert personal.status_code == enterprise.status_code == 200
    assert personal.json()["balance_units"] == 145001
    assert personal.json()["available_units"] == 125001
    assert personal.json()["reserved_units"] == 0
    assert personal.json()["space"] == "personal"
    assert (
        enterprise.json()["balance_units"]
        == enterprise.json()["available_units"]
        == 371250
    )
    assert enterprise.json()["reserved_units"] == 0
    assert enterprise.json()["space"] == "enterprise"
    assert (
        client.get(
            f"/api/v1/credits/balance?tenant_id={beta}", headers=employee
        ).status_code
        == 404
    )
    personal_entries = client.get("/api/v1/credits/entries", headers=employee).json()[
        "items"
    ]
    assert len(personal_entries) == 2
    assert str(grant_id) in {item["id"] for item in personal_entries}
    assert {item["source_key"] for item in personal_entries} == {
        "personal-seed",
        "expired-seed",
    }
    enterprise_entry = client.get(
        f"/api/v1/credits/entries?tenant_id={tenant}", headers=employee
    ).json()["items"]
    assert (
        len(enterprise_entry) == 1
        and enterprise_entry[0]["source_key"] == "enterprise-seed"
    )
    admin = signed_in(client, "admin@example.com")
    assert (
        client.get(f"/api/v1/credits/balance?tenant_id={tenant}", headers=admin).json()[
            "balance_units"
        ]
        == 371250
    )
    foreign_ledger = client.get(
        f"/api/v1/credits/entries?tenant_id={beta}", headers=admin
    )
    assert foreign_ledger.status_code == 404

    page = client.get("/account/credits", follow_redirects=False)
    assert page.status_code == 303
    from test_enterprise_members import web_login

    web_login(client, "employee@example.com")
    page = client.get("/account/credits")
    assert page.status_code == 200
    assert "12.5001" in page.text and "14.5001" in page.text
    assert "个人空间" in page.text and f"tenant_id={tenant}" in page.text
    enterprise_page = client.get(f"/account/credits?tenant_id={tenant}")
    assert "企业共享池" in enterprise_page.text and "37.125" in enterprise_page.text


def test_grants_are_idempotent_conflicts_fail_and_full_reversal_is_append_only(
    auth_client, organization
):
    engine, accounts, *_ = organization
    account = _personal_account(engine, accounts["employee"]["personal_workspace_id"])
    with Session(engine) as db, db.begin():
        first = grant_credits(
            db,
            account.id,
            Decimal("20.0000"),
            source_type="test",
            source_key="once",
            idempotency_key="once",
        )
        again = grant_credits(
            db,
            account.id,
            Decimal("20.0000"),
            source_type="test",
            source_key="once",
            idempotency_key="once",
        )
        assert first.id == again.id
        first_id = first.id
    with Session(engine) as db, db.begin():
        with pytest.raises(ApiError, match="Credit grant key was already used"):
            grant_credits(
                db,
                account.id,
                Decimal(21),
                source_type="test",
                source_key="once",
                idempotency_key="once",
            )

    with Session(engine) as db, db.begin():
        reversed_once = reverse_grant(
            db, account.id, first_id, idempotency_key="reverse-once"
        )
        reversed_again = reverse_grant(
            db, account.id, first_id, idempotency_key="reverse-once"
        )
        assert reversed_once.id == reversed_again.id
    with Session(engine) as db:
        account = db.get(CreditAccount, account.id)
        lot = db.scalar(select(CreditLot).where(CreditLot.account_id == account.id))
        entries = list(
            db.scalars(
                select(CreditLedgerEntry).where(
                    CreditLedgerEntry.account_id == account.id
                )
            )
        )
        assert account.balance_units == 0
        assert lot.remaining_units == 0
        assert sum(entry.amount_units for entry in entries) == account.balance_units

    for statement in (
        "UPDATE credit_ledger_entries SET amount_units = 0 WHERE id = :id",
        "DELETE FROM credit_ledger_entries WHERE id = :id",
    ):
        with pytest.raises(DatabaseError, match="credit ledger entries are immutable"):
            with engine.begin() as connection:
                connection.execute(text(statement), {"id": first_id})


def test_credit_database_rejects_cross_account_lot_and_reversal_references(
    auth_client, organization
):
    engine, accounts, *_ = organization
    account = _personal_account(engine, accounts["employee"]["personal_workspace_id"])
    other_account = _personal_account(
        engine, accounts["admin"]["personal_workspace_id"]
    )
    grant_id = _grant(engine, account.id, "10", "employee-seed", "employee-seed")
    other_grant_id = _grant(engine, other_account.id, "10", "admin-seed", "admin-seed")
    with Session(engine) as db:
        own_grant = db.get(CreditLedgerEntry, grant_id)
        foreign_grant = db.get(CreditLedgerEntry, other_grant_id)
        own_lot_id, foreign_lot_id = own_grant.lot_id, foreign_grant.lot_id

    insert = text(
        "INSERT INTO credit_ledger_entries "
        "(id, account_id, lot_id, entry_type, amount_units, source_type, source_key, "
        "idempotency_key, reverses_entry_id) VALUES "
        "(:id, :account_id, :lot_id, :entry_type, :amount_units, :source_type, :source_key, "
        ":idempotency_key, :reverses_entry_id)"
    )
    invalid_rows = (
        {
            "id": uuid4(),
            "account_id": account.id,
            "lot_id": foreign_lot_id,
            "entry_type": "grant",
            "amount_units": 1,
            "source_type": "test",
            "source_key": "foreign-lot",
            "idempotency_key": "foreign-lot",
            "reverses_entry_id": None,
        },
        {
            "id": uuid4(),
            "account_id": account.id,
            "lot_id": own_lot_id,
            "entry_type": "reversal",
            "amount_units": -1,
            "source_type": "reversal",
            "source_key": str(other_grant_id),
            "idempotency_key": "foreign-reversal",
            "reverses_entry_id": other_grant_id,
        },
    )
    for row in invalid_rows:
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                with pytest.raises(DatabaseError):
                    connection.execute(insert, row)
            finally:
                transaction.rollback()


def test_concurrent_duplicate_grants_and_reversals_create_one_entry(
    auth_client, organization
):
    engine, accounts, *_ = organization
    account = _personal_account(engine, accounts["employee"]["personal_workspace_id"])
    barrier = Barrier(2)

    def grant_concurrently():
        barrier.wait(timeout=10)
        return _grant(engine, account.id, "50", "parallel", "parallel")

    with ThreadPoolExecutor(max_workers=2) as pool:
        grant_ids = list(pool.map(lambda _: grant_concurrently(), range(2)))
    assert grant_ids[0] == grant_ids[1]

    barrier = Barrier(2)

    def reverse_concurrently():
        barrier.wait(timeout=10)
        with Session(engine) as db, db.begin():
            return reverse_grant(
                db, account.id, grant_ids[0], idempotency_key="parallel-reversal"
            ).id

    with ThreadPoolExecutor(max_workers=2) as pool:
        reversal_ids = list(pool.map(lambda _: reverse_concurrently(), range(2)))
    assert reversal_ids[0] == reversal_ids[1]
    with Session(engine) as db:
        total = db.scalar(
            select(func.sum(CreditLedgerEntry.amount_units)).where(
                CreditLedgerEntry.account_id == account.id
            )
        )
        assert total == 0
