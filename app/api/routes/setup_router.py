import hmac
import os

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.permissions import DEFAULT_ROLE_PAGES
from app.core.security import hash_password
from app.database.session import get_db
from app.models import Role, RoleType, User

from dotenv import load_dotenv

load_dotenv()

router = APIRouter(prefix="/setup", tags=["setup"])


class SetupIn(BaseModel):
    email: EmailStr
    full_name: str
    phone: str
    password: str = Field(min_length=10)
    setup_token: str


async def admin_exists(db: AsyncSession) -> bool:
    row = await db.scalar(
        select(User.id)
        .join(Role, Role.role_id == User.role_id)
        .where(Role.role_name == RoleType.super_admin)
        .limit(1)
    )
    return row is not None


async def ensure_roles(db: AsyncSession) -> None:
    for rt in RoleType:
        await db.execute(
            pg_insert(Role)
            .values(role_name=rt, pages=DEFAULT_ROLE_PAGES[rt], buildings=[])
            .on_conflict_do_nothing(index_elements=["role_name"])
        )
    await db.flush()


@router.get("/setup-status")
async def setup_status(db: AsyncSession = Depends(get_db)):

    return {"needs_setup": not await admin_exists(db)}


@router.post("/setup", status_code=status.HTTP_201_CREATED)
async def setup_admin(data: SetupIn, db: AsyncSession = Depends(get_db)):
    if await admin_exists(db):
        raise HTTPException(status.HTTP_404_NOT_FOUND)

    admin_email = os.environ["SUPERADMIN_EMAIL"].strip().lower()
    token_ok = hmac.compare_digest(data.setup_token, os.environ["SETUP_TOKEN"])
    if data.email.lower() != admin_email or not token_ok:

        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not allowed")

    await ensure_roles(db)
    sa_role = await db.scalar(
        select(Role).where(Role.role_name == RoleType.super_admin)
    )

    db.add(
        User(
            owner_id=None,
            phone=data.phone,
            full_name=data.full_name,
            email=admin_email,
            password_hash=hash_password(data.password),
            role_id=sa_role.role_id,
            must_change_password=False,
        )
    )
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Account already exists")
    return {"detail": "Admin account created"}
