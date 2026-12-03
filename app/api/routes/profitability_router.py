from datetime import date
import re
from typing import Literal
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select

from app.api.deps import require_roles
from app.database.session import get_db
from app.models.building import Building
from app.models.expenses import Expense
from app.models.rent import RentDue, RentPayment
from app.models.role import RoleType
from app.models.unit import Unit
from app.models.user import User
from app.schemas.rent_schema import scope

router = APIRouter(prefix="/profitability", tags=["profitability"])

ROLES = (RoleType.super_admin, RoleType.admin, RoleType.manager, RoleType.accountant)


def _bounds(mode: str, period: str) -> tuple[date, date]:
    """[start, end) dates of a month ('2026-10') or a year ('2026')."""
    pattern = r"\d{4}-(0[1-9]|1[0-2])" if mode == "month" else r"\d{4}"
    if not re.fullmatch(pattern, period):
        raise HTTPException(422, "period must be yyyy-mm for month, yyyy for year")
    y = int(period[:4])
    if mode == "year":
        return date(y, 1, 1), date(y + 1, 1, 1)
    m = int(period[5:])
    return date(y, m, 1), date(y + (m == 12), m % 12 + 1, 1)


async def _sums(db: AsyncSession, stmt) -> dict[int, float]:
    return {k: float(v or 0) for k, v in (await db.execute(stmt)).all()}


@router.get("/by_building")
async def by_building(
    mode: Literal["month", "year"] = "month",
    period: str = Query(...),
    building_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    """One row of raw sums per building. The frontend derives net, margin and occupancy."""
    start, end = _bounds(mode, period)

    buildings = (
        await db.scalars(
            scope(
                select(Building)
                .where(Building.is_active.is_(True))
                .order_by(Building.name),
                current,
                building_id,
            )
        )
    ).all()
    ids = [b.id for b in buildings] or [0]

    # Units: totals, occupied, and the monthly rent of vacant ones.
    units = {
        b: (total, occ, float(vac or 0))
        for b, total, occ, vac in (
            await db.execute(
                select(
                    Unit.building_id,
                    func.count(),
                    func.count().filter(Unit.status == "occupied"),
                    func.sum(Unit.monthly_rent).filter(Unit.status == "vacant"),
                )
                .where(Unit.building_id.in_(ids))
                .group_by(Unit.building_id)
            )
        ).all()
    }

    # "2026-10" matches month 2026-10 only; "2026" matches every month of the year.
    raised = await _sums(
        db,
        select(RentDue.building_id, func.sum(RentDue.amount))
        .where(RentDue.building_id.in_(ids), RentDue.month.like(f"{period}%"))
        .group_by(RentDue.building_id),
    )
    collected = await _sums(
        db,
        select(RentPayment.building_id, func.sum(RentPayment.amount))
        .where(
            RentPayment.building_id.in_(ids),
            RentPayment.paid_on >= start,
            RentPayment.paid_on < end,
        )
        .group_by(RentPayment.building_id),
    )

    expenses = await _sums(
        db,
        select(Expense.building_id, func.sum(Expense.amount))
        .where(
            Expense.building_id.in_(ids),
            Expense.expense_date >= start,
            Expense.expense_date < end,
        )
        .group_by(Expense.building_id),
    )

    all_dues = await _sums(
        db,
        select(RentDue.building_id, func.sum(RentDue.amount))
        .where(RentDue.building_id.in_(ids))
        .group_by(RentDue.building_id),
    )
    all_paid = await _sums(
        db,
        select(RentPayment.building_id, func.sum(RentPayment.amount))
        .where(RentPayment.building_id.in_(ids))
        .group_by(RentPayment.building_id),
    )

    out = []
    for b in buildings:
        total, occupied, vacant_rent = units.get(b.id, (0, 0, 0.0))
        out.append(
            {
                "building_id": b.id,
                "name": b.name,
                "type": b.building_type.value,
                "units": total,
                "occupied": occupied,
                "raised": raised.get(b.id, 0.0),
                "collected": collected.get(b.id, 0.0),
                "expenses": expenses.get(b.id, 0.0),
                "pending": max(0.0, all_dues.get(b.id, 0.0) - all_paid.get(b.id, 0.0)),
                "vacant_rent": vacant_rent,
            }
        )
    return out
