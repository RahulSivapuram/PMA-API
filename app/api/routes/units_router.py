from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import require_roles
from app.database.session import get_db
from app.models.building import Building, Floor
from app.models.role import RoleType
from app.models.tenants import Tenant
from app.models.unit import Unit, UnitStatus
from app.models.user import User
from app.schemas.units_schema import UnitUpdateRequest, UnitsCreateRequest

router = APIRouter(prefix="/units", tags=["units"])


async def building_for(db: AsyncSession, building_id: int, current: User) -> Building:
    b = await db.get(Building, building_id)
    if not b or (current.owner_id is not None and b.owner_id != current.owner_id):
        raise HTTPException(404, "Building not found")
    if current.role.role_name == RoleType.manager and b.manager_id != current.id:
        raise HTTPException(403, "Not your building")
    return b


async def ensure_floors(
    db: AsyncSession, b: Building, numbers: set[int]
) -> dict[int, int]:
    rows = await db.scalars(
        select(Floor).where(Floor.building_id == b.id, Floor.floor_number.in_(numbers))
    )
    found = {f.floor_number: f.id for f in rows}
    new = [Floor(building_id=b.id, floor_number=n) for n in numbers - found.keys()]
    db.add_all(new)
    await db.flush()
    found.update({f.floor_number: f.id for f in new})
    b.total_floors = await db.scalar(
        select(func.count()).select_from(Floor).where(Floor.building_id == b.id)
    )
    return found


@router.post("/{building_id}/add_units", status_code=201)
async def add_units(
    building_id: int,
    body: UnitsCreateRequest,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(
        require_roles(RoleType.super_admin, RoleType.admin, RoleType.manager)
    ),
):

    print("add units request: ", building_id, body, current)
    b = await building_for(db, building_id, current)
    nums = [u.unit_number.lower() for u in body.units]
    if len(set(nums)) != len(nums):
        raise HTTPException(400, "Duplicate unit numbers in request")
    clash = (
        await db.scalars(
            select(Unit.unit_number).where(
                Unit.building_id == b.id, func.lower(Unit.unit_number).in_(nums)
            )
        )
    ).all()
    if clash:
        raise HTTPException(409, f"Already exist: {', '.join(clash[:5])}")

    floors = await ensure_floors(db, b, {u.floor_number for u in body.units})
    db.add_all(
        Unit(
            building_id=b.id,
            floor_id=floors[u.floor_number],
            unit_number=u.unit_number,
            unit_type=u.unit_type,
            monthly_rent=u.monthly_rent,
            maintenance_charge=u.maintenance_charge,
            parking_fees=u.parking_fees,
            deposit_months=u.deposit_months,
            status=UnitStatus(u.status),
            security_deposit=(
                u.security_deposit
                if u.security_deposit is not None
                else u.monthly_rent * u.deposit_months
            ),
            furnishing=u.furnishing,
        )
        for u in body.units
    )
    await db.commit()
    return {"created": len(body.units)}


@router.get("/get_units")
async def get_units(
    building_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(
        require_roles(RoleType.super_admin, RoleType.admin, RoleType.manager)
    ),
):
    stmt = (
        select(
            Unit,
            Floor.floor_number,
            Building.name,
            Tenant.name,
        )
        .join(Floor, Floor.id == Unit.floor_id)
        .join(Building, Building.id == Unit.building_id)
        .where(Building.is_active.is_(True))
        .outerjoin(Tenant, Tenant.id == Unit.tenant_id)
        .order_by(Building.name, Floor.floor_number, Unit.unit_number)
    )
    if current.owner_id is not None:
        stmt = stmt.where(Building.owner_id == current.owner_id)
    if current.role.role_name == RoleType.manager:
        stmt = stmt.where(Building.manager_id == current.id)
    if building_id is not None:
        stmt = stmt.where(Building.id == building_id)

    return [
        {
            "id": u.id,
            "building_id": u.building_id,
            "building_name": bname,
            "floor_number": fnum,
            "unit_number": u.unit_number,
            "unit_type": u.unit_type,
            "monthly_rent": float(u.monthly_rent),
            "maintenance_charge": float(u.maintenance_charge),
            "parking_fees": float(u.parking_fees),
            "deposit_months": u.deposit_months,
            "security_deposit": float(u.security_deposit),
            "furnishing": u.furnishing,
            "status": u.status.value,
            "tenant_id": u.tenant_id,
            "tenant_name": tenant_name,
        }
        for u, fnum, bname, tenant_name in (await db.execute(stmt)).all()
    ]


@router.patch("/{building_id}/units/{unit_id}")
async def update_unit(
    building_id: int,
    unit_id: int,
    body: UnitUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(
        require_roles(RoleType.super_admin, RoleType.admin, RoleType.manager)
    ),
):
    b = await building_for(db, building_id, current)
    unit = await db.scalar(
        select(Unit).where(Unit.id == unit_id, Unit.building_id == b.id)
    )
    if not unit:
        raise HTTPException(404, "Unit not found")

    data = body.model_dump(exclude_unset=True, exclude_none=True)

    if "unit_number" in data:
        data["unit_number"] = data["unit_number"].strip()
        if not data["unit_number"]:
            raise HTTPException(400, "Unit number is required")
        clash = await db.scalar(
            select(Unit.id).where(
                Unit.building_id == b.id,
                Unit.id != unit.id,
                func.lower(Unit.unit_number) == data["unit_number"].lower(),
            )
        )
        if clash:
            raise HTTPException(409, f"Already exists: {data['unit_number']}")

    auto_deposit = unit.security_deposit == unit.monthly_rent * unit.deposit_months

    for key, value in data.items():
        setattr(unit, key, value)

    if auto_deposit and {"monthly_rent", "deposit_months"} & data.keys():
        unit.security_deposit = unit.monthly_rent * unit.deposit_months

    await db.commit()
    return {"updated": unit_id}
