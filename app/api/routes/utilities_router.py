from calendar import monthrange
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from sqlalchemy.dialects.postgresql import insert as pg_insert

from fastapi import APIRouter, Depends, HTTPException
from pytest import Session
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from app.api.deps import require_roles
from app.api.routes.expenses_router import ROLES
from app.database.session import get_db
from app.models.building import Building
from app.models.rent import RentDue, RentPayment
from app.models.role import RoleType
from app.models.tenants import Tenant, TenantStatus
from app.models.user import User
from app.models.utilities import (
    BillIn,
    Meter,
    MeterIn,
    MeterReading,
)

router = APIRouter(prefix="/utilities", tags=["utilities"])

MIN_UNITS = 15


def _period(month: str) -> date:
    try:
        return date.fromisoformat(month[:7] + "-01")
    except ValueError:
        raise HTTPException(422, "Invalid month")


async def building_for(db: AsyncSession, building_id: int, current: User) -> Building:
    b = await db.get(Building, building_id)
    if not b or (current.owner_id is not None and b.owner_id != current.owner_id):
        raise HTTPException(404, "Building not found")
    if current.role.role_name == RoleType.manager and b.manager_id != current.id:
        raise HTTPException(403, "Not your building")
    return b


def _meter(m: Meter):
    return {
        "id": m.id,
        "buildingId": m.building_id,
        "kind": m.kind.value,
        "unitId": m.unit_id,
        "ratePerUnit": float(m.rate_per_unit),
        "fixedCharge": float(m.fixed_charge),
        "openingReading": float(m.opening_reading),
    }


def _bill(r: MeterReading):
    return {
        "id": r.id,
        "meterId": r.meter_id,
        "month": r.period.strftime("%Y-%m"),
        "kind": r.meter.kind.value,
        "buildingId": r.meter.building_id,
        "previousReading": float(r.previous_reading),
        "currentReading": float(r.current_reading),
        "units": float(r.current_reading - r.previous_reading),
        "charge": float(r.charge),
        "billedTo": r.billed_to,
        "tenantName": r.tenant_name,
    }


def _next_month(ym: str) -> str:
    y, m = map(int, ym.split("-"))
    return f"{y + m // 12}-{m % 12 + 1:02d}"


async def ensure_dues(db, tenants: list[Tenant]) -> None:
    """Create missing Rent dues from lease start to the current month. Caller commits."""
    today_ym = date.today().strftime("%Y-%m")
    rows = []
    for t in tenants:
        ym = t.lease_start.strftime("%Y-%m")
        stop = min(today_ym, t.lease_end.strftime("%Y-%m"))
        while ym <= stop:
            rent, maintenance, parking = due_breakdown(t, ym)
            total = rent + maintenance + parking
            if total > 0:
                rows.append(
                    dict(
                        building_id=t.building_id,
                        unit_id=t.unit_id,
                        tenant_id=t.id,
                        month=ym,
                        kind="Rent",
                        amount=total,
                        rent_amount=rent,
                        maintenance_amount=maintenance,
                        parking_amount=parking,
                        due_date=due_date_for(t, ym),
                    )
                )

            ym = _next_month(ym)

    if rows:
        await db.execute(
            pg_insert(RentDue)
            .values(rows)
            .on_conflict_do_nothing(constraint="uq_due_tenant_month_kind")
        )


def due_date_for(t: Tenant, ym: str) -> date:
    y, m = map(int, _next_month(ym).split("-"))
    return date(y, m, min(t.rent_due_day, 28))


def due_breakdown(
    t: Tenant,
    ym: str,
    until: date | None = None,
) -> tuple[Decimal, Decimal, Decimal]:
    y, m = map(int, ym.split("-"))
    first = date(y, m, 1)
    last = date(y, m, monthrange(y, m)[1])

    start = max(first, t.lease_start)
    end = min(last, t.lease_end, until or last)

    if end < start:
        return Decimal(0), Decimal(0), Decimal(0)

    days = (end - start).days + 1

    rent = (t.monthly_rent * days / last.day).quantize(Decimal("1"), ROUND_HALF_UP)

    maintenance = t.maintenance_charge
    parking = t.parking_charge

    return rent, maintenance, parking


# -----------------------------------------------routes----------------------------------------------------------------------------


@router.get("/meters")
async def list_meters(
    db: AsyncSession = Depends(get_db), current: User = Depends(require_roles(*ROLES))
):
    result = await db.scalars(select(Meter).order_by(Meter.id))
    return [_meter(m) for m in result]


@router.get("/bills")
async def list_bills(
    db: AsyncSession = Depends(get_db), current: User = Depends(require_roles(*ROLES))
):
    result = await db.scalars(
        select(MeterReading)
        .options(selectinload(MeterReading.meter))  # _bill() uses r.meter
        .order_by(MeterReading.period)
    )
    return [_bill(r) for r in result]


@router.post("/meters", status_code=201)
async def add_meter(
    body: MeterIn,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    if body.unitId and await db.scalar(
        select(Meter.id).where(
            Meter.unit_id == body.unitId,
            Meter.kind == body.kind,
        )
    ):
        raise HTTPException(
            409,
            f"This unit already has a {body.kind.value} meter.",
        )

    m = Meter(
        building_id=body.buildingId,
        kind=body.kind,
        unit_id=body.unitId,
        rate_per_unit=body.ratePerUnit,
        fixed_charge=body.fixedCharge,
        opening_reading=body.openingReading,
    )

    db.add(m)
    await db.commit()
    await db.refresh(m)

    return _meter(m)


@router.post("/meters/{meter_id}/bills", status_code=201)
async def make_bill(
    meter_id: int,
    body: BillIn,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    m = await db.scalar(
        select(Meter).options(selectinload(Meter.unit)).where(Meter.id == meter_id)
    )
    if not m:
        raise HTTPException(404, "Meter not found")

    await building_for(db, m.building_id, current)
    p = _period(body.month)
    latest = await db.scalar(
        select(MeterReading)
        .where(MeterReading.meter_id == m.id)
        .order_by(MeterReading.period.desc())
        .limit(1)
    )
    if latest and latest.period == p:
        raise HTTPException(409, "Already billed for this month.")
    if latest and latest.period > p:
        raise HTTPException(409, "A later month is already billed for this meter.")
    prev = latest.current_reading if latest else m.opening_reading
    if body.reading < prev:
        raise HTTPException(422, "Reading is below the last reading.")
    units = body.reading - prev

    charge = m.fixed_charge if units <= MIN_UNITS else units * m.rate_per_unit

    tenant = None
    if m.unit and m.unit.tenant_id:
        t = await db.get(Tenant, m.unit.tenant_id)
        if t and t.status == TenantStatus.active:
            tenant = t.name

    r = MeterReading(
        meter_id=m.id,
        period=p,
        previous_reading=prev,
        current_reading=body.reading,
        charge=charge,
        billed_to="tenant" if tenant else "owner",
        tenant_name=tenant,
        billed_by_id=current.id,
    )

    if tenant and charge > 0:
        await ensure_dues(db, [t])
        due = await db.scalar(
            select(RentDue).where(
                RentDue.tenant_id == t.id,
                RentDue.month == p.strftime("%Y-%m"),
                RentDue.kind == "Rent",
            )
        )
        if not due:
            raise HTTPException(409, "This tenant has no rent due for that month.")
        due.amount += charge
        due.utility_amount += charge
        r.rent_due_id = due.id

    db.add(r)
    await db.commit()
    r = await db.scalar(
        select(MeterReading)
        .options(selectinload(MeterReading.meter))
        .where(MeterReading.meter_id == meter_id, MeterReading.period == p)
    )
    return _bill(r)


@router.delete("/bills/{bill_id}", status_code=204)
async def undo_bill(
    bill_id: int,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    r = await db.get(MeterReading, bill_id)
    if not r:
        raise HTTPException(404, "Bill not found")
    if await db.scalar(
        select(MeterReading.id).where(
            MeterReading.meter_id == r.meter_id, MeterReading.period > r.period
        )
    ):
        raise HTTPException(409, "Undo the later months first.")

    m = await db.get(Meter, r.meter_id)
    if r.rent_due_id:
        due = await db.get(RentDue, r.rent_due_id)
        paid = await db.scalar(
            select(func.sum(RentPayment.amount)).where(RentPayment.due_id == due.id)
        ) or Decimal(0)
        if paid > due.amount - r.charge:
            raise HTTPException(409, "The tenant has already paid towards this bill.")
        due.amount -= r.charge
        due.utility_amount -= r.charge

    await db.delete(r)
    await db.commit()


# async def undo_bill(
#     bill_id: int,
#     db: AsyncSession = Depends(get_db),
#     current: User = Depends(require_roles(*ROLES)),
# ):
#     r = await db.get(MeterReading, bill_id)
#     if not r:
#         raise HTTPException(404, "Bill not found")
#     if await db.scalar(
#         select(MeterReading.id).where(
#             MeterReading.meter_id == r.meter_id, MeterReading.period > r.period
#         )
#     ):
#         raise HTTPException(409, "Undo the later months first.")
#     await db.delete(r)
#     await db.commit()
