import secrets
import string

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import require_roles
from app.api.routes.auth import CAN_CREATE
from app.core.security import hash_password
from app.database.session import get_db
from app.models.role import Role, RoleType
from app.models.user import User
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload
from app.schemas.auth import RoleOut, UserOut
from app.schemas.users_roles_schema import (
    UpdateRoleRequest,
    UpdateUserRequest,
    UpdateUserRoleRequest,
)
import os
from dotenv import load_dotenv

load_dotenv()

router = APIRouter(prefix="/users_roles", tags=["usersndroles"])


@router.get("/getroles", response_model=list[RoleOut])
async def list_roles(
    db: AsyncSession = Depends(get_db),
    current: User = Depends(
        require_roles(RoleType.super_admin, RoleType.admin, RoleType.manager)
    ),
):
    result = await db.scalars(select(Role).order_by(Role.role_id))
    return result.all()


@router.get("/getusers", response_model=list[UserOut])
async def list_users(
    db: AsyncSession = Depends(get_db),
    current: User = Depends(
        require_roles(RoleType.super_admin, RoleType.admin, RoleType.manager)
    ),
):
    stmt = select(User).options(joinedload(User.role))
    result = await db.execute(stmt)
    users = result.scalars().all()
    return users


@router.put("/update_user_role/{user_id}")
async def update_user_role(
    user_id: int,
    body: UpdateUserRoleRequest,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(RoleType.super_admin, RoleType.admin)),
):
    user = await db.scalar(
        select(User).where(
            User.id == user_id,
            User.owner_id == current.owner_id,
        )
    )

    if not user:
        raise HTTPException(404, "User not found")

    current_role = current.role.role_name
    target_current_role = user.role.role_name

    # Only Super Admin can modify a Super Admin account.
    if (
        target_current_role == RoleType.super_admin
        and current_role != RoleType.super_admin
    ):
        raise HTTPException(403, "You cannot modify a Super Admin")

    # Use your existing role creation restrictions.
    if body.role_name not in CAN_CREATE[current_role]:
        raise HTTPException(403, "You cannot assign this role")

    new_role = await db.scalar(select(Role).where(Role.role_name == body.role_name))

    if not new_role:
        raise HTTPException(404, "Role not found")

    if body.role_name == RoleType.super_admin and current_role != RoleType.super_admin:
        raise HTTPException(403, "Only Super Admin can assign Super Admin")

    user.role_id = new_role.role_id

    await db.commit()
    await db.refresh(user, ["role"])

    return {
        "message": "User role updated successfully",
        "user": UserOut.model_validate(user),
    }


@router.put("/update_role/{role_id}")
async def update_role(
    role_id: int,
    body: UpdateRoleRequest,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(RoleType.super_admin, RoleType.admin)),
):
    role = await db.scalar(select(Role).where(Role.role_id == role_id))

    if not role:
        raise HTTPException(404, "Role not found")

    current_role = current.role.role_name

    # Only Super Admin can modify Super Admin permissions.
    if role.role_name == RoleType.super_admin and current_role != RoleType.super_admin:
        raise HTTPException(
            403,
            "You cannot modify Super Admin permissions",
        )

    # Admin and Super Admin always have full access.
    if role.role_name in (
        RoleType.admin,
        RoleType.super_admin,
    ):
        raise HTTPException(
            400,
            "Admin and Super Admin permissions cannot be restricted",
        )

    # Validate that page keys are supported.
    invalid_pages = set(body.pages) - set(os.getenv("PAGE_ACCESS_KEYS"))

    if invalid_pages:
        raise HTTPException(
            400,
            f"Invalid pages: {', '.join(sorted(invalid_pages))}",
        )

    # Remove duplicate values.
    role.buildings = list(dict.fromkeys(body.buildings))
    role.pages = list(dict.fromkeys(body.pages))

    await db.commit()
    await db.refresh(role)

    return {
        "message": "Role permissions updated successfully",
        "role": {
            "role_id": role.role_id,
            "role_name": role.role_name,
            "buildings": role.buildings,
            "pages": role.pages,
        },
    }


@router.put("/update_user/{user_id}")
async def update_user(
    user_id: int,
    body: UpdateUserRequest,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(RoleType.super_admin, RoleType.admin)),
):
    user = await db.scalar(
        select(User).where(
            User.id == user_id,
            User.owner_id == current.owner_id,
        )
    )

    if not user:
        raise HTTPException(404, "User not found")

    # Admin cannot edit a Super Admin account.
    if (
        user.role.role_name == RoleType.super_admin
        and current.role.role_name != RoleType.super_admin
    ):
        raise HTTPException(403, "You cannot update a Super Admin")

    email = str(body.email).lower()

    existing_user = await db.scalar(
        select(User).where(
            User.email == email,
            User.id != user_id,
        )
    )

    if existing_user:
        raise HTTPException(409, "Email already registered")

    user.full_name = body.full_name.strip()
    user.email = email
    user.phone = body.phone.strip()

    await db.commit()
    await db.refresh(user, ["role"])

    return {
        "message": "User updated successfully",
        "user": UserOut.model_validate(user),
    }


def _temp_password(n: int = 12) -> str:
    chars = string.ascii_letters + string.digits
    return "".join(secrets.choice(chars) for _ in range(n))


@router.post("/reset_password/{user_id}")
async def reset_password(
    user_id: int,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(RoleType.super_admin, RoleType.admin)),
):
    target = await db.scalar(
        select(User).options(selectinload(User.role)).where(User.id == user_id)
    )
    if not target or (
        current.owner_id is not None and target.owner_id != current.owner_id
    ):
        raise HTTPException(404, "User not found")
    if target.id == current.id:
        raise HTTPException(400, "Use change password for your own account")

    if (
        target.role.role_name in (RoleType.super_admin, RoleType.admin)
        and current.role.role_name != RoleType.super_admin
    ):
        raise HTTPException(403, "You cannot reset this user's password")

    temp = _temp_password()
    target.password_hash = hash_password(temp)
    target.must_change_password = True
    await db.commit()
    return {"temporary_password": temp}


class PasswordChangeIn(BaseModel):
    new_password: str = Field(min_length=8, max_length=128)


@router.post("/change_password/{user_id}")
async def change_password(
    user_id: int,
    body: PasswordChangeIn,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(RoleType.super_admin, RoleType.admin)),
):
    target = await db.scalar(
        select(User).options(selectinload(User.role)).where(User.id == user_id)
    )
    if not target or (
        current.owner_id is not None and target.owner_id != current.owner_id
    ):
        raise HTTPException(404, "User not found")
    if target.id == current.id and current.role.role_name != RoleType.super_admin:
        raise HTTPException(400, "Use change my password for your own account")
    if (
        target.role.role_name in (RoleType.super_admin, RoleType.admin)
        and current.role.role_name != RoleType.super_admin
    ):
        raise HTTPException(403, "You cannot change this user's password")

    target.password_hash = hash_password(body.new_password)
    await db.commit()
    return {"message": "Password updated"}
