from fastapi import APIRouter, Depends
from sqlalchemy import select

from app.api.deps import require_roles
from app.database.session import get_db
from app.models.role import Role, RoleType
from app.models.user import User
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload
from app.schemas.auth import RoleOut, UserOut

router = APIRouter(prefix="/users_roles", tags=["usersndroles"])


@router.get("/getroles", response_model=list[RoleOut])
async def list_roles(
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(RoleType.super_admin, RoleType.admin)),
):
    result = await db.scalars(select(Role).order_by(Role.role_id))
    return result.all()


@router.get("/getusers", response_model=list[UserOut])
async def list_users(
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(RoleType.super_admin, RoleType.admin)),
):
    stmt = select(User).options(joinedload(User.role))
    result = await db.execute(stmt)
    users = result.scalars().all()
    return users
