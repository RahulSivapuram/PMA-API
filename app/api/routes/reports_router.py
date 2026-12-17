from datetime import date
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_roles
from app.database.session import get_db
from app.models.building import Building
from app.models.expenses import Expense
from app.models.rent import RentDue, RentPayment
from app.models.reservation import Reservation
from app.models.role import RoleType
from app.models.tenants import Tenant
from app.models.unit import Unit
from app.models.user import User

router = APIRouter(prefix="/reports", tags=["reports"])
ROLES = (RoleType.super_admin, RoleType.admin, RoleType.manager, RoleType.accountant)


def col(key, label, type="text"):
    return {"key": key, "label": label, "type": type}


async def _buildings(db, current, building_id):
    stmt = (
        select(Building.id, Building.name)
        .where(Building.is_active.is_(True))
        .order_by(Building.name)
    )
    if current.owner_id is not None:
        stmt = stmt.where(Building.owner_id == current.owner_id)
    if current.role.role_name == RoleType.manager:
        stmt = stmt.where(Building.manager_id == current.id)
    if building_id is not None:
        stmt = stmt.where(Building.id == building_id)
    return (await db.execute(stmt)).all()


async def _sum_by_building(db, value, bcol, *conds):
    rows = await db.execute(
        select(bcol, func.coalesce(func.sum(value), 0)).where(*conds).group_by(bcol)
    )
    return {k: float(v) for k, v in rows.all()}


def _total(rows, keys):
    return {k: round(sum(r[k] for r in rows), 2) for k in keys}


async def pnl(db, blds, d1, d2):
    ids = [b[0] for b in blds]

    inc = await _sum_by_building(
        db,
        RentPayment.amount,
        RentPayment.building_id,
        RentPayment.building_id.in_(ids),
        RentPayment.paid_on.between(d1, d2),
    )

    # Include forfeited reservation amounts in collected income
    forfeited = await _sum_by_building(
        db,
        Reservation.amount,
        Reservation.building_id,
        Reservation.building_id.in_(ids),
        Reservation.status == "forfeited",
        Reservation.forfeited_on.between(d1, d2),
    )

    exp = await _sum_by_building(
        db,
        Expense.amount,
        Expense.building_id,
        Expense.building_id.in_(ids),
        Expense.expense_date.between(d1, d2),
    )

    rows = []
    for bid, name in blds:
        rent = inc.get(bid, 0) + forfeited.get(bid, 0)
        util = 0.0
        e = exp.get(bid, 0)

        total = rent + util

        rows.append(
            {
                "building": name,
                "rent": rent,
                "utility": util,
                "income": total,
                "expenses": e,
                "net": total - e,
                "margin": round((total - e) * 100 / total) if total else 0,
            }
        )

    t = _total(rows, ["rent", "utility", "income", "expenses", "net"])
    t["building"] = "All buildings"
    t["margin"] = round(t["net"] * 100 / t["income"]) if t["income"] else 0

    cols = [
        col("building", "Building"),
        col("rent", "Rent and maintenance", "inr"),
        col("utility", "Utility recoveries", "inr"),
        col("income", "Total income", "inr"),
        col("expenses", "Expenses", "inr"),
        col("net", "Net operating income", "inr"),
        col("margin", "Margin", "pct"),
    ]

    return cols, rows, t


async def rent(db, blds, d1, d2):
    ids = [b[0] for b in blds]

    raised = await _sum_by_building(
        db,
        RentDue.amount,
        RentDue.building_id,
        RentDue.building_id.in_(ids),
        RentDue.due_date.between(d1, d2),
    )

    got = await _sum_by_building(
        db,
        RentPayment.amount,
        RentDue.building_id,
        RentDue.building_id.in_(ids),
        RentDue.due_date.between(d1, d2),
        RentPayment.due_id == RentDue.id,
    )

    # Include forfeited reservation amounts in collected
    forfeited = await _sum_by_building(
        db,
        Reservation.amount,
        Reservation.building_id,
        Reservation.building_id.in_(ids),
        Reservation.status == "forfeited",
        Reservation.forfeited_on.between(d1, d2),
    )

    rows = []
    for bid, name in blds:
        r = raised.get(bid, 0)
        c = got.get(bid, 0) + forfeited.get(bid, 0)

        rows.append(
            {
                "building": name,
                "raised": r,
                "collected": c,
                "pending": r - got.get(bid, 0),
                "pct": round(c * 100 / r) if r else 0,
            }
        )

    t = _total(rows, ["raised", "collected", "pending"])
    t["building"] = "All buildings"
    t["pct"] = round(t["collected"] * 100 / t["raised"]) if t["raised"] else 0

    cols = [
        col("building", "Building"),
        col("raised", "Rent raised", "inr"),
        col("collected", "Collected", "inr"),
        col("pending", "Pending", "inr"),
        col("pct", "Collected %", "pct"),
    ]

    return cols, rows, t


async def dues(db, blds, d1, d2):
    ids = [b[0] for b in blds]
    res = await db.execute(
        select(RentDue, Tenant.name, Unit.unit_number, Building.name)
        .join(Tenant, Tenant.id == RentDue.tenant_id)
        .join(Unit, Unit.id == RentDue.unit_id)
        .join(Building, Building.id == RentDue.building_id)
        .where(RentDue.building_id.in_(ids), RentDue.due_date <= d2)
        .order_by(Building.name, RentDue.due_date)
    )
    data = res.all()
    paid = {}
    if data:
        paid = {
            k: float(v)
            for k, v in (
                await db.execute(
                    select(RentPayment.due_id, func.sum(RentPayment.amount))
                    .where(RentPayment.due_id.in_([r[0].id for r in data]))
                    .group_by(RentPayment.due_id)
                )
            ).all()
        }
    rows = []
    for d, tn, un, bn in data:
        bal = float(d.amount) - paid.get(d.id, 0)
        if bal > 0:
            rows.append(
                {
                    "building": bn,
                    "unit": un,
                    "tenant": tn,
                    "month": d.month,
                    "due_date": d.due_date.isoformat(),
                    "amount": float(d.amount),
                    "paid": paid.get(d.id, 0),
                    "balance": bal,
                    "days": max(0, (d2 - d.due_date).days),
                }
            )
    t = _total(rows, ["amount", "paid", "balance"])
    t["building"] = "Total"
    cols = [
        col("building", "Building"),
        col("unit", "Unit"),
        col("tenant", "Tenant"),
        col("month", "Month"),
        col("due_date", "Due", "date"),
        col("amount", "Amount", "inr"),
        col("paid", "Paid", "inr"),
        col("balance", "Balance", "inr"),
        col("days", "Days late", "num"),
    ]
    return cols, rows, t


async def expenses(db, blds, d1, d2):
    names = dict(blds)
    res = await db.scalars(
        select(Expense)
        .where(
            Expense.building_id.in_(list(names)), Expense.expense_date.between(d1, d2)
        )
        .order_by(Expense.expense_date, Expense.id)
    )
    rows = [
        {
            "date": e.expense_date.isoformat(),
            "building": names[e.building_id],
            "category": e.category,
            "vendor": e.vendor or "-",
            "status": e.status.value,
            "amount": float(e.amount),
        }
        for e in res
    ]
    t = _total(rows, ["amount"])
    t["date"] = "Total"
    cols = [
        col("date", "Date", "date"),
        col("building", "Building"),
        col("category", "Category"),
        col("vendor", "Vendor"),
        col("status", "Status"),
        col("amount", "Amount", "inr"),
    ]
    return cols, rows, t


KINDS = {
    "pnl": ("Profit and loss", pnl),
    "rent": ("Rent collection", rent),
    "dues": ("Dues and pending", dues),
    "expenses": ("Expenses", expenses),
}


# ---------------------------------------------------routes-------------------------------------------------------------------------


@router.get("/{kind}")
async def report(
    kind: Literal["pnl", "rent", "dues", "expenses"],
    date_from: date,
    date_to: date,
    building_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    if date_to < date_from:
        raise HTTPException(400, "End date is before the start date")
    blds = await _buildings(db, current, building_id)
    title, fn = KINDS[kind]
    cols, rows, totals = (
        await fn(db, blds, date_from, date_to) if blds else ([], [], {})
    )
    return {"title": title, "columns": cols, "rows": rows, "totals": totals}
