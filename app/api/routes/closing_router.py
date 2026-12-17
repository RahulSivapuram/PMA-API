from datetime import date, datetime, timedelta, timezone
from app.database.session import get_db
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import (
    Date,
    DateTime,
    ForeignKey,
    String,
    UniqueConstraint,
    func,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.deps import require_roles
from app.api.routes.expenses_router import ROLES
from app.database.base import Base, TimestampMixin
from app.models.building import Building
from app.models.expenses import Expense, ExpenseStatus
from app.models.montlyclosing import MonthClosing
from app.models.rent import RentDue, RentPayment
from app.models.reservation import Reservation
from app.models.role import RoleType
from app.models.tenants import Tenant
from app.models.unit import Unit
from app.models.user import User
from app.schemas.rent_schema import scope


class ReopenIn(BaseModel):
    reason: str


router = APIRouter(prefix="/closing", tags=["closing"])
ADMINS = (RoleType.super_admin, RoleType.admin)


async def _owner_id(db: AsyncSession, current) -> int:
    """Owner of the buildings this user can see (uses your scope() helper)."""
    stmt = scope(
        select(Building.owner_id).where(Building.is_active.is_(True)), current, None
    )
    owners = (await db.scalars(stmt)).all()
    if not owners:
        raise HTTPException(404, "No buildings found for this user.")
    return owners[0]


def _period(month: str) -> date:
    try:
        return date.fromisoformat(month[:7] + "-01")
    except ValueError:
        raise HTTPException(422, "Invalid month")


async def assert_period_open(db: AsyncSession, owner_id: int, d: date):
    """Call from payment / expense / meter-bill create, update and delete."""
    c = await db.scalar(
        select(MonthClosing).where(
            MonthClosing.owner_id == owner_id, MonthClosing.period == d.replace(day=1)
        )
    )
    if c and c.status == "closed":
        raise HTTPException(409, f"{d:%B %Y} is closed. Reopen it to make changes.")


def _f(x):
    return float(x or 0)


def _compute(db: AsyncSession, owner_id: int, p: date) -> dict:
    m = p.strftime("%Y-%m")
    nxt = (p + timedelta(days=32)).replace(day=1)
    blds = db.execute(
        select(
            Building.id, Building.name, Building.occupied_units, Building.total_units
        ).where(Building.owner_id == owner_id)
    ).all()
    ids = [b.id for b in blds]
    stats = {
        b.id: {
            "id": b.id,
            "name": b.name,
            "collected": 0.0,
            "expenses": 0.0,
            "pending": 0.0,
        }
        for b in blds
    }

    dues_n, dues_amt = db.execute(
        select(func.count(RentDue.id), func.sum(RentDue.amount)).where(
            RentDue.building_id.in_(ids), RentDue.month == m
        )
    ).one()

    in_month = (
        RentPayment.building_id.in_(ids),
        RentPayment.paid_on >= p,
        RentPayment.paid_on < nxt,
    )
    pay = db.execute(
        select(
            RentPayment.building_id,
            func.count(RentPayment.id),
            func.sum(RentPayment.amount),
        )
        .where(*in_month)
        .group_by(RentPayment.building_id)
    ).all()
    for bid, n, amt in pay:
        stats[bid]["collected"] = _f(amt)

    forfeited = db.execute(
        select(
            Reservation.building_id,
            func.sum(Reservation.amount),
        )
        .where(
            Reservation.building_id.in_(ids),
            Reservation.status == "forfeited",
            Reservation.forfeited_on >= p,
            Reservation.forfeited_on < nxt,
        )
        .group_by(Reservation.building_id)
    ).all()

    for bid, amt in forfeited:
        stats[bid]["collected"] += _f(amt)
    receipts_n, receipts_amt = sum(r[1] for r in pay), sum(_f(r[2]) for r in pay)
    no_receipt = (
        db.scalar(
            select(func.count(RentPayment.id)).where(
                *in_month, RentPayment.receipt_no.is_(None)
            )
        )
        or 0
    )

    ex = db.execute(
        select(
            Expense.building_id,
            func.count(Expense.id),
            func.sum(Expense.amount),
            func.count(Expense.id).filter(Expense.status == ExpenseStatus.unpaid),
        )
        .where(
            Expense.building_id.in_(ids),
            Expense.expense_date >= p,
            Expense.expense_date < nxt,
        )
        .group_by(Expense.building_id)
    ).all()
    for bid, n, amt, _u in ex:
        stats[bid]["expenses"] = _f(amt)
    exp_n, exp_amt = sum(r[1] for r in ex), sum(_f(r[2]) for r in ex)
    unpaid_n = sum(r[3] for r in ex)

    # paid so far per due, as of the end of this month
    paid = (
        select(RentPayment.due_id, func.sum(RentPayment.amount).label("s"))
        .where(RentPayment.paid_on < nxt)
        .group_by(RentPayment.due_id)
        .subquery()
    )
    paid_s = func.coalesce(paid.c.s, 0)
    overpaid = (
        db.scalar(
            select(func.count(RentDue.id))
            .outerjoin(paid, paid.c.due_id == RentDue.id)
            .where(
                RentDue.building_id.in_(ids),
                RentDue.month <= m,
                paid_s > RentDue.amount,
            )
        )
        or 0
    )
    mismatches = overpaid + no_receipt

    # outstanding up to and including this month
    bal = RentDue.amount - paid_s
    out = db.execute(
        select(
            RentDue.building_id,
            RentDue.month,
            RentDue.kind,
            bal.label("bal"),
            Tenant.name,
            Unit.unit_number,
            Building.name,
        )
        .select_from(RentDue)
        .outerjoin(paid, paid.c.due_id == RentDue.id)
        .join(Tenant, Tenant.id == RentDue.tenant_id)
        .join(Unit, Unit.id == RentDue.unit_id)
        .join(Building, Building.id == RentDue.building_id)
        .where(RentDue.building_id.in_(ids), RentDue.month <= m, bal > 0)
        .order_by(bal.desc())
    ).all()
    for r in out:
        stats[r[0]]["pending"] += _f(r[3])
    out_total = sum(_f(r[3]) for r in out)

    for s in stats.values():
        s["net"] = s["collected"] - s["expenses"]
        s["marginPct"] = round(s["net"] * 100 / s["collected"]) if s["collected"] else 0
    collected = sum(s["collected"] for s in stats.values())
    expenses = sum(s["expenses"] for s in stats.values())
    units, occ = sum(b.total_units for b in blds), sum(b.occupied_units for b in blds)

    return {
        "checks": {
            "rent": {
                "dues": dues_n,
                "due": _f(dues_amt),
                "collected": collected,
                "ok": dues_n > 0,
            },
            "expenses": {
                "count": exp_n,
                "total": exp_amt,
                "unpaid": unpaid_n,
                "ok": unpaid_n == 0,
            },
            "reconciled": {
                "receipts": receipts_n,
                "total": receipts_amt,
                "mismatches": mismatches,
                "ok": mismatches == 0,
            },
            "outstanding": {
                "count": len(out),
                "total": out_total,
                "ok": len(out) == 0,
                "items": [
                    {
                        "tenant": r[4],
                        "unit": r[5],
                        "building": r[6],
                        "month": date.fromisoformat(r[1] + "-01").strftime("%B %Y")
                        + ("" if r[2] == "Rent" else f" ({r[2]})"),
                        "amount": _f(r[3]),
                    }
                    for r in out[:5]
                ],
            },
        },
        "owner": {
            "collected": collected,
            "expenses": expenses,
            "net": collected - expenses,
            "marginPct": (
                round((collected - expenses) * 100 / collected) if collected else 0
            ),
            "occupancyPct": round(occ * 100 / units) if units else 0,
        },
        "buildings": list(stats.values()),
    }


async def _uname(db: AsyncSession, uid: int | None):
    u = await db.get(User, uid) if uid else None
    return getattr(u, "full_name", None) or getattr(u, "email", None)


async def _view(db: AsyncSession, c: MonthClosing | None, data: dict, p: date) -> dict:
    closed = bool(c and c.status == "closed")
    return {
        **data,
        "month": p.strftime("%Y-%m"),
        "status": "closed" if closed else "open",
        "canClose": (not closed) and data["checks"]["reconciled"]["ok"],
        "closedAt": c.closed_at.isoformat() if closed else None,
        "closedBy": await _uname(db, c.closed_by_id) if closed else None,
        "reopenReason": c.reopen_reason if c else None,
    }


async def _get(db: AsyncSession, owner_id: int, p: date):
    return await db.scalar(
        select(MonthClosing).where(
            MonthClosing.owner_id == owner_id, MonthClosing.period == p
        )
    )


async def _live(db: AsyncSession, oid: int, p: date) -> dict:
    return await db.run_sync(
        lambda sync_db: _compute(sync_db, oid, p)
    )  # reuses sync queries


# ------------------------------------routes------------------------------------------------------------
@router.get("/{month}")
async def get_closing(
    month: str,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    p, oid = _period(month), await _owner_id(db, current)
    c = await _get(db, oid, p)
    data = (
        c.snapshot
        if c and c.status == "closed" and c.snapshot
        else await _live(db, oid, p)
    )
    return await _view(db, c, data, p)


@router.post("/{month}/close")
async def close_month(
    month: str,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    p, oid = _period(month), await _owner_id(db, current)
    c = await _get(db, oid, p)
    if c and c.status == "closed":
        raise HTTPException(409, "Already closed.")
    data = await _live(db, oid, p)
    if not data["checks"]["reconciled"]["ok"]:
        raise HTTPException(
            409,
            "Some receipts have problems (overpaid dues or missing receipt numbers). Fix them before closing.",
        )
    if not c:
        c = MonthClosing(owner_id=oid, period=p)
        db.add(c)
    c.status, c.snapshot = "closed", data
    c.closed_by_id, c.closed_at = current.id, datetime.now(timezone.utc)
    await db.commit()
    return await _view(db, c, data, p)


@router.post("/{month}/reopen")
async def reopen_month(
    month: str,
    body: ReopenIn,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ADMINS)),
):
    p, oid = _period(month), await _owner_id(db, current)
    c = await _get(db, oid, p)
    if not c or c.status != "closed":
        raise HTTPException(409, "This month isn't closed.")
    if not body.reason.strip():
        raise HTTPException(422, "Give a reason for reopening.")
    c.status, c.reopen_reason = "open", body.reason.strip()
    c.reopened_by_id, c.reopened_at = current.id, datetime.now(timezone.utc)
    await db.commit()
    return await _view(db, c, await _live(db, oid, p), p)
