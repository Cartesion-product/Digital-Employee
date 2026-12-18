"""Read-only lookups across orders, receipts, usage and the immutable ledger."""

from collections import defaultdict
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.orm import aliased

from ..credits_models import CreditLedgerEntry as Entry
from ..membership_models import MembershipCreditCycle as Cycle
from ..model_calls import ModelCall as Call
from ..models import PasswordIdentity
from ..order_models import (
    FulfillmentEvent,
    PaymentCallbackFailure as Failure,
    PaymentReceipt as Receipt,
    PaymentReplay as Replay,
    PurchaseOrder as Order,
)
from ..quota_models import CreditReservation as Reservation
from ..refund_models import PurchaseRefundReview as Refund
from ..task_models import TaskOwner
from .call_portal import with_billing
from .models import AuditEvent, Department, Tenant

PAGE_SIZE = 15
GRANTS = ("purchase_package", "purchase_gift")


def _identity(query):
    try:
        return UUID(query)
    except ValueError:
        return None


def _match(query, text_columns, ids):
    matches = [column.icontains(query, autoescape=True) for column in text_columns]
    if identity := _identity(query):
        matches.extend(column == identity for column in ids)
    return or_(*matches)


def _events(query):
    return select(AuditEvent.object_id).where(AuditEvent.request_id == query)


def _entries(query):
    return select(Entry).where(_match(query, (Entry.request_id,), (Entry.id, Entry.lot_id)))


def _grant_orders(query):
    # A reversal identifies the original grant through the immutable entry link.
    matched = _entries(query).subquery()
    grants = select(Entry.id, Entry.source_key, Entry.source_type).where(
        or_(Entry.id.in_(select(matched.c.id)), Entry.id.in_(select(matched.c.reverses_entry_id)))
    ).subquery()
    return or_(
        cast(Order.id, String).in_(
            select(grants.c.source_key).where(grants.c.source_type.in_(GRANTS))
        ),
        Order.id.in_(select(Cycle.order_id).where(Cycle.credit_entry_id.in_(select(grants.c.id)))),
    )


def _orders(q, history):
    statement = select(Order, PasswordIdentity.email).join(PasswordIdentity, PasswordIdentity.user_id == Order.buyer_id)
    if q:
        receipts = select(Receipt.order_id).outerjoin(Replay).where(
            _match(q, (Receipt.request_id, Replay.request_id), (Receipt.event_id,))
        )
        statement = statement.where(or_(
            _match(q, (PasswordIdentity.email, Order.beneficiary),
                   (Order.id, Order.payment_id, Order.account_id, Order.request_key, Order.tenant_id, Order.buyer_id)),
            Order.id.in_(receipts),
            Order.id.in_(select(Failure.order_id).where(_failure_match(q))),
            Order.id.in_(select(Cycle.order_id).where(
                _match(q, (cast(Cycle.subscription_id, String),), (Cycle.id, Cycle.subscription_id)))),
            Order.id.in_(select(Refund.order_id).where(_match(q, (Refund.external_refund_id,), (Refund.id,)))),
            Order.id.in_(_events(q)),
            _grant_orders(q),
        ))
    elif not history:
        statement = statement.where(
            Order.payment_status == "paid",
            Order.fulfillment.has(
                (FulfillmentEvent.status.in_(("review", "pending")))
                & FulfillmentEvent.last_error.is_distinct_from("refunded_before_fulfillment")
            ),
        )
    return statement.order_by(Order.created_at.desc(), Order.id.desc())


def _failure_match(q):
    return _match(q, (Failure.request_id, Failure.outcome_code, Failure.currency, Failure.result),
                  (Failure.event_id, Failure.order_id, Failure.payment_id))


def _failures(q):
    statement = select(Failure, Order).outerjoin(Order, Order.id == Failure.order_id)
    if q:
        statement = statement.where(_failure_match(q))
    return statement.order_by(Failure.received_at.desc(), Failure.id.desc())


def _replays(q):
    statement = select(Replay, Receipt, Order).join_from(Replay, Receipt).join_from(Receipt, Order)
    if q:
        statement = statement.where(_match(
            q, (Replay.request_id, Receipt.request_id),
            (Replay.event_id, Order.id, Order.payment_id),
        ))
    return statement.order_by(Replay.last_received_at.desc(), Replay.event_id.desc())


def _calls(q, history):
    statement = with_billing()
    if q:
        statement = statement.where(or_(
            _match(q, (Call.code, Call.provider, Call.upstream_model, Call.provider_request_id, Call.response_id,
                       PasswordIdentity.email, Tenant.name, Department.name, Entry.request_id, Reservation.request_id),
                   (Call.id, Call.task_id, Call.reservation_id, TaskOwner.user_id, TaskOwner.tenant_id,
                    Reservation.account_id, Entry.id)),
            Call.id.in_(_events(q)),
        ))
    elif not history:
        difference = (Call.billing_state == "settled") & (
            Call.charged_units.is_distinct_from(-func.coalesce(Entry.amount_units, 0))
            | Reservation.settled_units.is_distinct_from(-func.coalesce(Entry.amount_units, 0))
        )
        statement = statement.where(or_(Call.billing_state.in_(("unknown", "reserved")), difference))
    return statement.order_by(Call.started_at.desc(), Call.id.desc())


@dataclass
class Page:
    rows: list
    total: int
    number: int
    pages: int


def _page(db, statement, page):
    total = db.scalar(select(func.count()).select_from(statement.order_by(None).subquery()))
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    number = min(max(1, page), pages)
    rows = db.execute(statement.limit(PAGE_SIZE).offset((number - 1) * PAGE_SIZE)).all() if total else []
    return Page(rows, total, number, pages)


def search(db, query, history, numbers):
    return {
        "orders": _page(db, _orders(query, history), numbers["orders"]),
        "calls": _page(db, _calls(query, history), numbers["calls"]),
        "failures": _page(db, _failures(query), numbers["failures"]),
        "replays": _page(db, _replays(query), numbers["replays"]),
    }


@dataclass
class Evidence:
    receipts: list = field(default_factory=list)
    grants: list = field(default_factory=list)
    cycle: Cycle | None = None
    refund: str | None = None

    @property
    def paid(self):
        return any(receipt.result == "paid" for receipt, _ in self.receipts)


def order_evidence(db, rows):
    evidence = defaultdict(Evidence)
    orders = {order.id: order for order, _ in rows}
    if not orders:
        return evidence
    for receipt, replay in db.execute(
        select(Receipt, Replay).outerjoin(Replay).where(Receipt.order_id.in_(orders))
        .order_by(Receipt.received_at.desc(), Receipt.event_id.desc())
    ):
        evidence[receipt.order_id].receipts.append((receipt, replay))
    for order_id, status in db.execute(
        select(Refund.order_id, Refund.status).where(Refund.order_id.in_(orders), Refund.status != "rejected")
    ):
        if evidence[order_id].refund != "credits_reversed":
            evidence[order_id].refund = status
    cycle_grants = {}
    for cycle in db.scalars(select(Cycle).where(Cycle.order_id.in_(orders))):
        evidence[cycle.order_id].cycle = cycle
        if cycle.credit_entry_id:
            cycle_grants[cycle.credit_entry_id] = cycle.order_id
    source_ids = {str(key): key for key in orders}
    reversal = aliased(Entry)
    for grant, undo in db.execute(
        select(Entry, reversal).outerjoin(reversal, reversal.reverses_entry_id == Entry.id)
        .where(or_(
            Entry.source_type.in_(GRANTS) & Entry.source_key.in_(source_ids),
            Entry.id.in_(cycle_grants),
        )).order_by(Entry.created_at, Entry.id)
    ):
        order_id = cycle_grants.get(grant.id) or source_ids[grant.source_key]
        if grant.account_id == orders[order_id].account_id:
            evidence[order_id].grants.append((grant, undo))
    return evidence
