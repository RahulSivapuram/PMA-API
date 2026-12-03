from datetime import date
from decimal import Decimal
from typing import Any
import re
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_roles
from app.api.routes.units_router import building_for
from app.database.session import get_db
from app.models.building import Building
from app.models.role import RoleType
from app.models.tenants import Tenant, TenantStatus
from app.models.unit import Unit, UnitStatus
from app.models.user import User

router = APIRouter(prefix="/tenants", tags=["tenants"])
ROLES = (RoleType.super_admin, RoleType.admin, RoleType.manager)


class TenantIn(BaseModel):
    unit_id: int
    activate: bool = False
    name: str = Field(max_length=150)
    mobile: str
    email: str | None = None
    id_type: str | None = None
    id_number: str | None = None
    works_at: str | None = None
    occupants: int = Field(default=1, ge=1)
    lease_start: date
    lease_end: date
    monthly_rent: Decimal = Field(gt=0)
    maintenance_charge: Decimal = Field(default=0, ge=0)
    rent_due_day: int = Field(default=5, ge=1, le=28)
    annual_hike_pct: Decimal = Field(default=0, ge=0, le=100)
    security_deposit: Decimal = Field(default=0, ge=0)
    deposit_received: Decimal = Field(default=0, ge=0)
    deposit_mode: str | None = None
    deposit_date: date | None = None
    documents: list[dict[str, Any]] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def _name(cls, v):
        v = v.strip()
        if not v:
            raise ValueError("must not be empty")
        return v

    @field_validator("mobile")
    @classmethod
    def _mobile(cls, v):
        if not re.fullmatch(r"\d{10}", v):
            raise ValueError("Mobile must be exactly 10 digits")
        return v


def _out(t: Tenant, unit_number: str, building_name: str) -> dict:
    return {
        "id": t.id,
        "building_id": t.building_id,
        "building_name": building_name,
        "unit_id": t.unit_id,
        "unit_number": unit_number,
        "name": t.name,
        "mobile": t.mobile,
        "email": t.email,
        "id_type": t.id_type,
        "id_number": t.id_number,
        "works_at": t.works_at,
        "occupants": t.occupants,
        "lease_start": t.lease_start,
        "lease_end": t.lease_end,
        "monthly_rent": float(t.monthly_rent),
        "maintenance_charge": float(t.maintenance_charge),
        "rent_due_day": t.rent_due_day,
        "annual_hike_pct": float(t.annual_hike_pct),
        "security_deposit": float(t.security_deposit),
        "deposit_received": float(t.deposit_received),
        "deposit_mode": t.deposit_mode,
        "deposit_date": t.deposit_date,
        "documents": t.documents,
        "status": t.status.value,
        "pending_amount": 0,  # needs the rent-collection module
        "created_at": t.created_at.date(),
    }


async def _tenant_for(db: AsyncSession, tenant_id: int, current: User):
    t = await db.get(Tenant, tenant_id)
    if not t:
        raise HTTPException(404, "Tenant not found")
    await building_for(db, t.building_id, current)  # access check
    unit = await db.get(Unit, t.unit_id)
    return t, unit


@router.get("/get_tenants")
async def get_tenants(
    building_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    stmt = (
        select(Tenant, Unit.unit_number, Building.name)
        .join(Unit, Unit.id == Tenant.unit_id)
        .join(Building, Building.id == Tenant.building_id)
        .where(Building.is_active.is_(True))
        .order_by(Tenant.name)
    )
    if current.owner_id is not None:
        stmt = stmt.where(Building.owner_id == current.owner_id)
    if current.role.role_name == RoleType.manager:
        stmt = stmt.where(Building.manager_id == current.id)
    if building_id is not None:
        stmt = stmt.where(Building.id == building_id)
    return [_out(t, un, bn) for t, un, bn in (await db.execute(stmt)).all()]


@router.post("/{building_id}/add_tenant", status_code=201)
async def add_tenant(
    building_id: int,
    body: TenantIn,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    b = await building_for(db, building_id, current)
    unit = await db.get(Unit, body.unit_id)
    if not unit or unit.building_id != b.id:
        raise HTTPException(400, "Unit does not belong to this building")
    if body.lease_end <= body.lease_start:
        raise HTTPException(400, "Lease must end after it starts")
    if body.deposit_received > body.security_deposit:
        raise HTTPException(400, "Received deposit exceeds the deposit amount")
    if body.activate and unit.status != UnitStatus.vacant:
        raise HTTPException(409, f"Unit {unit.unit_number} is no longer vacant")

    data = body.model_dump(exclude={"activate"})
    t = Tenant(building_id=b.id, status=TenantStatus.draft, **data)
    db.add(t)
    await db.flush()
    if body.activate:
        t.status = TenantStatus.active
        unit.status = UnitStatus.occupied
        unit.tenant_id = t.id
    await db.commit()
    return {"id": t.id, "status": t.status.value}


@router.post("/{tenant_id}/activate")
async def activate_tenant(
    tenant_id: int,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    t, unit = await _tenant_for(db, tenant_id, current)
    if t.status != TenantStatus.draft:
        raise HTTPException(400, "Only a draft can be activated")
    if unit.status != UnitStatus.vacant:
        raise HTTPException(409, f"Unit {unit.unit_number} is no longer vacant")
    t.status = TenantStatus.active
    unit.status = UnitStatus.occupied
    unit.tenant_id = t.id
    await db.commit()
    return {"status": "active"}


@router.post("/{tenant_id}/end_lease")
async def end_lease(
    tenant_id: int,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    t, unit = await _tenant_for(db, tenant_id, current)
    if t.status == TenantStatus.ended:
        raise HTTPException(400, "Lease already ended")
    if t.status == TenantStatus.active and unit and unit.tenant_id == t.id:
        unit.status = UnitStatus.vacant
        unit.tenant_id = None
    t.status = TenantStatus.ended
    t.ended_on = date.today()
    await db.commit()
    return {"status": "ended"}
