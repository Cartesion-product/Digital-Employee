"""Release rehearsal checks for migration, backup, restore and restart safety.

The test deliberately uses a PostgreSQL custom-format dump.  SQLite copies or ORM
fixtures do not exercise the database restore path that a deployment relies on.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import select, text
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session
from fastapi.testclient import TestClient

from saas_api.app import create_app
from saas_api.catalog import ModelRate, PlatformModel
from saas_api.credits_models import CreditAccount, CreditLedgerEntry, CreditLot
from saas_api.database import database_engine
from saas_api.model_calls import ModelCall
from saas_api.models import PersonalWorkspace, User
from saas_api.order_models import FulfillmentEvent, PaymentReceipt, PurchaseOrder
from saas_api.organizations.models import Department, MemberDepartment, Membership, Tenant
from saas_api.organizations.resource_models import Release, ReleaseDepartment, Resource, Version
from saas_api.product_models import PlatformProduct
from saas_api.quota_models import CreditReservation
from saas_api.task_models import TaskOwner
from saas_api.vault import seal


API_DIR = Path(__file__).resolve().parents[1]
COMPOSE_FILE = API_DIR / "compose.yaml"
TEST_PG_USER = "hermes_saas_test"
TEST_PG_DATABASE = "hermes_saas_test"


def test_m24_release_manifest_matches_migration_and_runtime_contract():
    manifest_path = API_DIR.parent / "deploy" / "release-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    heads = ScriptDirectory.from_config(Config(str(API_DIR / "alembic.ini"))).get_heads()
    assert manifest["migration_head"] in heads
    assert manifest["previous_release_head"] == "0022_rate_activation"
    assert manifest["desktop"]["model_configuration"] == "server_catalog_only"
    assert "SAAS_DATA_KEY" in manifest["server"]["required_secrets"]
    assert manifest["optional_integrations"]["password_recovery_smtp"]["authentication_requires_starttls"]
    assert "sk-" not in json.dumps(manifest)


def _compose(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE_FILE), *args],
        cwd=API_DIR,
        check=check,
        capture_output=True,
        text=True,
    )


def _docker_container() -> str:
    result = _compose("ps", "-q", "postgres-test")
    container = result.stdout.strip()
    if not container:
        raise RuntimeError("postgres-test container is not running")
    return container


def _admin_url(value: URL) -> URL:
    return value.set(database=TEST_PG_DATABASE)


def _database_name(value: URL) -> str:
    name = value.database
    if not name or not name.replace("_", "").isalnum():
        raise AssertionError("The rehearsal database name must be a safe identifier")
    return name


def _create_database(admin_url: URL, name: str) -> None:
    with psycopg.connect(
        admin_url.set(drivername="postgresql").render_as_string(hide_password=False),
        autocommit=True,
        connect_timeout=5,
    ) as connection:
        connection.execute(f'CREATE DATABASE "{name}"')


def _drop_database(admin_url: URL, name: str) -> None:
    with psycopg.connect(
        admin_url.set(drivername="postgresql").render_as_string(hide_password=False),
        autocommit=True,
        connect_timeout=5,
    ) as connection:
        connection.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def _pg_dump(container: str, database: str, destination: Path) -> None:
    remote = f"/tmp/{destination.stem}.dump"
    subprocess.run(
        ["docker", "exec", container, "pg_dump", "-U", TEST_PG_USER, "-d", database, "-Fc", "-f", remote],
        check=True,
        capture_output=True,
        text=True,
    )
    try:
        subprocess.run(["docker", "cp", f"{container}:{remote}", str(destination)], check=True, capture_output=True, text=True)
    finally:
        subprocess.run(["docker", "exec", container, "rm", "-f", remote], check=False, capture_output=True, text=True)


def _pg_restore(container: str, database: str, dump: Path) -> None:
    remote = f"/tmp/{dump.name}"
    subprocess.run(["docker", "cp", str(dump), f"{container}:{remote}"], check=True, capture_output=True, text=True)
    try:
        subprocess.run(
            ["docker", "exec", container, "pg_restore", "-U", TEST_PG_USER, "-d", database,
             "--no-owner", "--no-privileges", remote],
            check=True,
            capture_output=True,
            text=True,
        )
    finally:
        subprocess.run(["docker", "exec", container, "rm", "-f", remote], check=False, capture_output=True, text=True)


def _seed_release_state(engine) -> dict[str, UUID | int | str]:
    now = datetime.now(UTC)
    user_id, workspace_id, tenant_id = uuid4(), uuid4(), uuid4()
    membership_id, department_id = uuid4(), uuid4()
    operator_id = uuid4()
    model_id, rate_id, task_id = uuid4(), uuid4(), uuid4()
    reservation_id = uuid4()
    product_id, order_id, payment_id = uuid4(), uuid4(), uuid4()
    resource_id, version_id, release_id = uuid4(), uuid4(), uuid4()
    with Session(engine) as db, db.begin():
        db.add_all([User(id=user_id), User(id=operator_id)])
        db.flush()
        db.add_all([
            PersonalWorkspace(id=workspace_id, user_id=user_id),
            Tenant(id=tenant_id, name="M24 验收企业"),
        ])
        db.flush()
        db.add_all([
            Department(id=department_id, tenant_id=tenant_id, name="验收部"),
            Membership(id=membership_id, tenant_id=tenant_id, user_id=user_id, role="admin"),
        ])
        db.flush()
        db.add(MemberDepartment(tenant_id=tenant_id, membership_id=membership_id, department_id=department_id))
        db.add_all([
            PlatformModel(
                id=model_id, code="m24-rehearsal", label="M24 Rehearsal", active=True, is_default=False,
                revision=1, provider="rehearsal", upstream_model="rehearsal-model", base_url="https://provider.example.com/v1",
                key_ciphertext=None, timeout=30, parameters={"max_tokens": 16},
            ),
            PlatformProduct(
                id=product_id, sku="m24-credit-pack", version=1, revision=1, kind="credit_pack", audience="enterprise",
                status="published", name="M24 验收积分包", description="release rehearsal", currency="CNY",
                price_amount=Decimal("9.9000"), credit_units=1000, gift_units=100, duration_days=30, created_by=operator_id,
            ),
            Resource(id=resource_id, tenant_id=tenant_id, kind="agents", name="验收助手", revision=1, active=True, reachable=True),
        ])
        db.flush()
        tenant_account = db.scalar(select(CreditAccount).where(CreditAccount.tenant_id == tenant_id))
        assert tenant_account is not None
        account_id = tenant_account.id
        lot_id = uuid4()
        grant_id = uuid4()
        db.add(CreditLot(
            id=lot_id, account_id=tenant_account.id, source_type="m24", source_key="grant",
            original_units=1100, remaining_units=1100, expires_at=now + timedelta(days=30),
        ))
        db.flush()
        db.add(CreditLedgerEntry(
            id=grant_id, account_id=tenant_account.id, lot_id=lot_id, entry_type="grant", amount_units=1100,
            source_type="m24", source_key="grant", idempotency_key="m24-grant", created_by=operator_id, request_id="m24-grant",
        ))
        db.add(ModelRate(
            id=rate_id, model_id=model_id, revision=1, input_points=Decimal("1.0000"), output_points=Decimal("2.0000"),
            effective_at=now,
        ))
        db.add(Version(
            id=version_id, tenant_id=tenant_id, resource_id=resource_id, revision=1, version="v1",
            definition={"role": "验收"}, actor_id=operator_id, request_hash=hashlib.sha256(b"m24-version").hexdigest(),
        ))
        db.flush()
        db.add(Release(
            id=release_id, tenant_id=tenant_id, template_id=resource_id, revision=1, version=1,
            manifest={"version": 1, "files": []}, archive=b"m24-release-v1", actor_id=operator_id,
            request_hash=hashlib.sha256(b"m24-release").hexdigest(),
        ))
        db.add(ReleaseDepartment(tenant_id=tenant_id, release_id=release_id, department_id=department_id))
        db.add(PurchaseOrder(
            id=order_id, request_key=uuid4(), buyer_id=user_id, account_id=tenant_account.id, tenant_id=tenant_id,
            beneficiary="M24 验收企业", product_id=product_id, snapshot={"sku": "m24-credit-pack", "credit_units": 1000},
            currency="CNY", amount=Decimal("9.9000"), payment_id=payment_id, payment_status="paid", paid_at=now,
        ))
        db.flush()
        db.add(PaymentReceipt(event_id=uuid4(), request_id="m24-paid", order_id=order_id, result="paid"))
        db.add(FulfillmentEvent(order_id=order_id, status="issued"))
        db.add(TaskOwner(
            id=task_id, user_id=user_id, request_id=uuid4(), personal_workspace_id=None,
            tenant_id=tenant_id, membership_id=membership_id, department_id=department_id,
        ))
        db.flush()
        db.add(CreditReservation(
            id=reservation_id, account_id=tenant_account.id, tenant_id=tenant_id, membership_id=membership_id,
            personal_workspace_id=None, department_id=department_id, idempotency_key="m24-inflight", cycle_start=date.today(),
            cycle_end=date.today() + timedelta(days=31), reserved_units=100, settled_units=None, status="reserved",
            request_id="m24-inflight",
        ))
        db.flush()
        db.add(ModelCall(
            id=uuid4(), task_id=task_id, model_id=model_id, code="m24-rehearsal", provider="rehearsal",
            upstream_model="rehearsal-model", revision=1, streaming=False, is_test=False, started_at=now,
            finished_at=None, state="running", http_status=None, duration_ms=None, first_byte_ms=None,
            response_bytes=None, provider_request_id=None, response_id=None, response_model=None, usage=None,
            finish_reason=None, error=None, rate_id=rate_id, rate_revision=1, input_rate_units=10000,
            output_rate_units=20000, estimated_units=100, charged_units=None, reservation_id=reservation_id,
            billing_state="reserved", request_body=seal("m24-request", b'{"messages":[{"role":"user","content":"rehearsal"}]}'),
            response_body=None,
        ))
    return {
        "tenant_id": tenant_id,
        "membership_id": membership_id,
        "department_id": department_id,
        "order_id": order_id,
        "reservation_id": reservation_id,
        "release_id": release_id,
        "account_id": account_id,
    }


def _snapshot(engine, state: dict[str, UUID | int | str]) -> dict[str, object]:
    with engine.connect() as connection:
        return {
            "paid_order": connection.execute(text(
                "SELECT payment_status, beneficiary FROM purchase_orders WHERE id = :id"
            ), {"id": state["order_id"]}).one(),
            "grant": connection.execute(text(
                "SELECT amount_units, source_key FROM credit_ledger_entries WHERE account_id = :id AND entry_type = 'grant'"
            ), {"id": state["account_id"]}).one(),
            "reservation": connection.execute(text(
                "SELECT status, reserved_units, settled_units FROM credit_reservations WHERE id = :id"
            ), {"id": state["reservation_id"]}).one(),
            "member": connection.execute(text(
                "SELECT role, status FROM memberships WHERE id = :id"
            ), {"id": state["membership_id"]}).one(),
            "release": connection.execute(text(
                "SELECT version, octet_length(archive) FROM releases WHERE id = :id"
            ), {"id": state["release_id"]}).one(),
            "model_call": connection.execute(text(
                "SELECT state, billing_state FROM model_calls WHERE reservation_id = :id"
            ), {"id": state["reservation_id"]}).one(),
        }


def test_m24_release_rehearsal_backup_restore_and_restart(empty_database: URL, monkeypatch: pytest.MonkeyPatch):
    """A head backup can be restored, upgraded from the previous revision, and served."""

    docker = shutil.which("docker")
    if not docker:
        if os.getenv("M24_REQUIRE_DOCKER") == "1":
            pytest.fail("M24 rehearsal requires Docker for pg_dump and pg_restore")
        pytest.skip("Docker is required for the M24 database backup rehearsal")

    monkeypatch.setenv("SAAS_DATA_KEY", base64.b64encode(os.urandom(32)).decode())
    config = Config(str(API_DIR / "alembic.ini"))
    command.upgrade(config, "head")
    engine = database_engine(empty_database)
    state = _seed_release_state(engine)
    expected = _snapshot(engine, state)

    container = _docker_container()
    restore_name = f"m24_restore_{uuid4().hex}"
    admin_url = _admin_url(empty_database)
    dump_path = Path(tempfile.gettempdir()) / f"{restore_name}.dump"
    try:
        _create_database(admin_url, restore_name)
        _pg_dump(container, _database_name(empty_database), dump_path)
        _pg_restore(container, restore_name, dump_path)

        restored_url = empty_database.set(database=restore_name)
        with monkeypatch.context() as restored_environment:
            restored_environment.setenv("SAAS_DATABASE_URL", restored_url.render_as_string(hide_password=False))
            restored_engine = database_engine(restored_url)
            assert _snapshot(restored_engine, state) == expected

            # Drop and replay the newest migration to model a deploy from the previous release.
            command.downgrade(config, "0022_rate_activation")
            command.upgrade(config, "head")
            command.upgrade(config, "head")
            with TestClient(create_app()) as client:
                assert client.get("/health/live").json() == {"status": "live"}
                assert client.get("/health/ready").json() == {"status": "ready"}
                assert client.get("/health/fulfillment").json() == {"status": "disabled"}
            assert _snapshot(restored_engine, state) == expected
    finally:
        _drop_database(admin_url, restore_name)
        dump_path.unlink(missing_ok=True)
