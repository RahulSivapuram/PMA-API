from decimal import Decimal

from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.deps import require_roles
from app.database.session import get_db
from app.models.building import Building, BuildingType, Floor
from app.models.owner import Owner
from app.models.role import Role, RoleType
from app.models.unit import Unit, UnitStatus
from app.models.user import User
from app.schemas.building_schema import (
    BuildingCreateRequest,
    BuildingListOut,
    BuildingOut,
    BuildingUpdateRequest,
    FloorOut,
)
from sqlalchemy.orm import selectinload

from app.schemas.units_schema import FloorCreate

router = APIRouter(prefix="/buildings", tags=["buildings"])


def _to_out(b: Building) -> BuildingOut:
    out = BuildingOut.model_validate(b)
    out.manager_name = b.manager.full_name if b.manager else None
    return out


@router.post("/add_building", status_code=status.HTTP_201_CREATED)
async def add_building(
    body: BuildingCreateRequest,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(
        require_roles(RoleType.super_admin, RoleType.admin, RoleType.manager)
    ),
):
    try:

        if current.owner_id is not None:
            owner_id = current.owner_id
        else:
            if body.owner_id is None:
                raise HTTPException(400, "owner_id is required")
            if not await db.get(Owner, body.owner_id):
                raise HTTPException(404, "Owner not found")
            owner_id = body.owner_id

        if await db.scalar(
            select(Building.id).where(
                Building.owner_id == owner_id, Building.name == body.name
            )
        ):
            raise HTTPException(409, "A building with this name already exists")

        manager_id = None
        if body.manager_id is not None:
            mgr = await db.scalar(
                select(User)
                .join(Role)
                .where(
                    User.id == body.manager_id,
                    User.owner_id == owner_id,
                    Role.role_name == RoleType.manager,
                )
            )
            if not mgr:
                raise HTTPException(400, "Invalid manager")
            manager_id = mgr.id
        else:
            manager_id = body.manager_id

        building = Building(
            code=f"BLD-{uuid4().hex[:12]}",
            owner_id=owner_id,
            user_id=current.id,
            manager_id=manager_id,
            name=body.name,
            building_type=body.building_type,
            location=body.location,
            card_color=body.card_color,
            amenities=body.amenities,
            total_floors=body.floors,
        )
        db.add(building)
        await db.flush()
        building.code = f"BLD-{building.id:04d}"
        db.add_all(
            Floor(building_id=building.id, floor_number=n) for n in range(body.floors)
        )
        await db.commit()
        return {
            "message": "Building created successfully",
            "id": building.id,
            "code": building.code,
        }

    except HTTPException:
        await db.rollback()
        raise
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "Building creation failed: duplicate or invalid data")
    except SQLAlchemyError:
        await db.rollback()
        raise HTTPException(500, "Building creation failed")


@router.put("/update_building/{building_id}")
async def update_building(
    building_id: int,
    body: BuildingUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(
        require_roles(RoleType.super_admin, RoleType.admin, RoleType.manager)
    ),
):
    try:
        building = await db.get(Building, building_id)

        if not building or (
            current.owner_id is not None and building.owner_id != current.owner_id
        ):
            raise HTTPException(404, "Building not found")

        data = body.model_dump(exclude_unset=True)

        if data.get("name") is not None:
            name = data["name"].strip()
            if len(name) < 2:
                raise HTTPException(400, "Name is too short")
            if await db.scalar(
                select(Building.id).where(
                    Building.owner_id == building.owner_id,
                    Building.name == name,
                    Building.id != building.id,
                )
            ):
                raise HTTPException(409, "A building with this name already exists")
            building.name = name

        if data.get("location") is not None:
            location = data["location"].strip()
            if not location:
                raise HTTPException(400, "Location is required")
            building.location = location

        if data.get("building_type") is not None:
            building.building_type = data["building_type"]

        if data.get("amenities") is not None:
            building.amenities = data["amenities"]

        if "manager_id" in data:
            if data["manager_id"] is None:
                building.manager_id = None
            else:
                mgr = await db.scalar(
                    select(User)
                    .join(Role)
                    .where(
                        User.id == data["manager_id"],
                        User.owner_id == building.owner_id,
                        Role.role_name == RoleType.manager,
                    )
                )
                if not mgr:
                    raise HTTPException(400, "Invalid manager")
                building.manager_id = mgr.id

        await db.commit()
        return {"message": "Building updated successfully", "id": building.id}

    except HTTPException:
        await db.rollback()
        raise
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "Update failed: duplicate or invalid data")
    except SQLAlchemyError:
        await db.rollback()
        raise HTTPException(500, "Update failed")


@router.get("/get_buildings", response_model=BuildingListOut)
async def get_buildings(
    owner_id: int | None = None,
    building_type: BuildingType | None = None,
    q: str | None = None,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(
        require_roles(RoleType.super_admin, RoleType.admin, RoleType.manager)
    ),
):
    stmt = (
        select(Building)
        .options(selectinload(Building.manager))
        .where(Building.is_active.is_(True))
        .order_by(Building.name)
    )

    if current.owner_id is not None:
        stmt = stmt.where(Building.owner_id == current.owner_id)
    elif owner_id is not None:
        stmt = stmt.where(Building.owner_id == owner_id)

    if current.role.role_name == RoleType.manager:
        stmt = stmt.where(Building.manager_id == current.id)

    if building_type:
        stmt = stmt.where(Building.building_type == building_type)
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(Building.name.ilike(like) | Building.location.ilike(like))

    buildings = (await db.scalars(stmt)).all()

    ids = [b.id for b in buildings]
    counts = {}
    if ids:
        rows = await db.execute(
            select(
                Unit.building_id,
                func.count(Unit.id),
                func.count(case((Unit.status == UnitStatus.occupied, 1))),
            )
            .where(Unit.building_id.in_(ids))
            .group_by(Unit.building_id)
        )
        counts = {bid: (total, occ) for bid, total, occ in rows.all()}

    items = []
    for b in buildings:
        out = _to_out(b)
        total, occ = counts.get(b.id, (0, 0))
        out.total_units = total
        out.occupied_units = occ
        out.occupancy_pct = (
            Decimal(occ * 100 / total).quantize(Decimal("0.01"))
            if total
            else Decimal("0.00")
        )
        items.append(out)
    return BuildingListOut(
        total_buildings=len(items),
        total_units=sum(b.total_units for b in items),
        occupied_units=sum(b.occupied_units for b in items),
        items=items,
    )


@router.get("/{building_id}/floors", response_model=list[FloorOut])
async def get_floors(
    building_id: int,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(
        require_roles(RoleType.super_admin, RoleType.admin, RoleType.manager)
    ),
):
    b = await db.get(Building, building_id)
    if not b or (current.owner_id is not None and b.owner_id != current.owner_id):
        raise HTTPException(404, "Building not found")
    if current.role.role_name == RoleType.manager and b.manager_id != current.id:
        raise HTTPException(403, "Not your building")

    floors = await db.scalars(
        select(Floor)
        .where(Floor.building_id == building_id)
        .order_by(Floor.floor_number.desc())
    )
    return floors.all()


@router.post("/{building_id}/floors", response_model=list[FloorOut], status_code=201)
async def add_floors(
    building_id: int,
    body: FloorCreate,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(
        require_roles(RoleType.super_admin, RoleType.admin, RoleType.manager)
    ),
):
    b = await db.get(Building, building_id)

    if not b or (current.owner_id is not None and b.owner_id != current.owner_id):
        raise HTTPException(404, "Building not found")

    if current.role.role_name == RoleType.manager and b.manager_id != current.id:
        raise HTTPException(403, "Not your building")

    floor_numbers = list(range(body.from_floor, body.to_floor + 1))

    # Check existing floors
    existing = await db.scalars(
        select(Floor.floor_number).where(
            Floor.building_id == building_id, Floor.floor_number.in_(floor_numbers)
        )
    )

    existing_numbers = set(existing.all())

    if existing_numbers:
        raise HTTPException(409, f"Floors already exist: {sorted(existing_numbers)}")

    new_floors = [
        Floor(building_id=building_id, floor_number=number) for number in floor_numbers
    ]

    db.add_all(new_floors)

    b.total_floors = max(b.total_floors or 0, body.to_floor)

    await db.commit()

    for floor in new_floors:
        await db.refresh(floor)

    return new_floors
