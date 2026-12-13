from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from pytest import Session
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from app.api.deps import require_roles
from app.api.routes.expenses_router import ROLES
from app.database.session import get_db
from app.models.user import User
from app.models.utilities import (
    BillIn,
    Meter,
    MeterIn,
    MeterReading,
)

router = APIRouter(prefix="/utilities", tags=["utilities"])


def _period(month: str) -> date:
    try:
        return date.fromisoformat(month[:7] + "-01")
    except ValueError:
        raise HTTPException(422, "Invalid month")


def _tenant_name(unit) -> str | None:
    """Replace with your Tenant lookup using unit.tenant_id."""
    return None


def _meter(m: Meter):
    return {
        "id": m.id,
        "buildingId": m.building_id,
        "kind": m.kind.value,
        "name": m.name,
        "serial": m.serial,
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
        select(Meter.id).where(Meter.unit_id == body.unitId, Meter.kind == body.kind)
    ):
        raise HTTPException(409, f"This unit already has a {body.kind.value} meter.")
    if await db.scalar(select(Meter.id).where(Meter.serial == body.serial.strip())):
        raise HTTPException(409, f"Meter ID {body.serial} is already in use.")
    m = Meter(
        building_id=body.buildingId,
        kind=body.kind,
        name=body.name.strip(),
        serial=body.serial.strip(),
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

    if units == 0:
        charge = m.fixed_charge
    else:
        charge = units * m.rate_per_unit
    tenant = _tenant_name(m.unit) if m.unit and m.unit.tenant_id else None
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
    db.add(r)
    await db.commit()
    r = await db.scalar(  # reload with meter so _bill() doesn't lazy-load
        select(MeterReading)
        .options(selectinload(MeterReading.meter))
        .where(MeterReading.id == r.id)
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
    await db.delete(r)
    await db.commit()
