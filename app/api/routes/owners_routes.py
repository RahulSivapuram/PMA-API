from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.exc import SQLAlchemyError

from app.api.deps import require_roles
from app.database.session import get_db
from app.models.building import Building
from app.models.owner import Owner, OwnerSettings
from app.models.role import RoleType

from app.models.unit import Unit
from app.models.user import User
from app.schemas.owner_schema import AddOwnerRequest, OwnerOut, OwnerWithCountsOut

router = APIRouter(prefix="/owners", tags=["owners"])


CAN_CREATE = {RoleType.super_admin: set(RoleType)}


@router.post("/add_owner", status_code=201)
async def addOwner(
    body: AddOwnerRequest,
    crole: str,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(RoleType.super_admin)),
):
    try:

        if crole not in CAN_CREATE[crole]:
            raise HTTPException(403, "You Are Restricted To Create The Owner")

        email = body.email.lower() if body.email else None
        if email and await db.scalar(select(Owner).where(Owner.email == email)):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "Owner creation failed: email already registered",
            )

        new_owner = Owner(id=current.id, **body.model_dump())
        db.add(new_owner)
        await db.flush()

        await db.execute(
            update(User)
            .where(User.id == current.id, User.owner_id.is_(None))
            .values(owner_id=new_owner.id)
        )
        await db.commit()

        return {"message": "Owner created successfully"}

    except HTTPException:
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR, "Owner creation failed"
        )
    except SQLAlchemyError:
        await db.rollback()
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR, "Owner creation failed"
        )


@router.get("/get_owners", response_model=list[OwnerWithCountsOut])
async def get_owners(
    db: AsyncSession = Depends(get_db),
):
    stmt = (
        select(
            Owner,
            func.count(func.distinct(Building.id)).label("total_buildings"),
            func.count(func.distinct(Unit.id)).label("total_units"),
            func.count(func.distinct(User.id)).label("total_users"),
        )
        .outerjoin(Building, Owner.id == Building.owner_id)
        .outerjoin(Unit, Building.id == Unit.building_id)
        .outerjoin(User, Owner.id == User.owner_id)
        .group_by(Owner.id)
        .order_by(Owner.name)
    )

    result = await db.execute(stmt)

    owners_data = []
    for owner, total_buildings, total_units, total_users in result.all():
        owner.total_buildings = total_buildings
        owner.total_units = total_units
        owner.total_users = total_users
        owners_data.append(owner)

    return owners_data


async def _my_owner(db: AsyncSession, user: User) -> Owner:
    owner = await db.get(Owner, user.owner_id) if user.owner_id else None
    if owner is None:
        raise HTTPException(404, "No owner is linked to this account")
    return owner


@router.get("/me", response_model=OwnerSettings)
async def get_my_owner(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_roles(RoleType.super_admin, RoleType.admin)),
):
    return await _my_owner(db, user)


@router.put("/me", response_model=OwnerSettings)
async def update_my_owner(
    body: OwnerSettings,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_roles(RoleType.super_admin, RoleType.admin)),
):
    owner = await _my_owner(db, user)
    for k, v in body.model_dump().items():
        setattr(owner, k, v)
    await db.commit()
    return owner
