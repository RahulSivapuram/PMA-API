from datetime import datetime, timezone
import secrets
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.api.deps import get_current_user, require_roles
from app.core.security import (
    create_access_token,
    generate_refresh_token,
    hash_password,
    hash_refresh_token,
    verify_password,
)
from app.database.session import get_db

from app.models.role import RoleType
from app.models.user import RefreshToken, Role, User
from app.schemas.auth import (
    AuthResponse,
    ChangePasswordRequest,
    CreateUserRequest,
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    TokenResponse,
    UserOut,
)

router = APIRouter(prefix="/auth", tags=["auth"])


async def _issue_tokens(db: AsyncSession, user: User) -> TokenResponse:
    raw, token_hash, expires = generate_refresh_token()
    db.add(RefreshToken(user_id=user.id, token_hash=token_hash, expires_at=expires))
    await db.flush()
    return TokenResponse(
        access_token=create_access_token(
            user.id, user.owner_id, user.role.role_name.value
        ),
        refresh_token=raw,
    )


CAN_CREATE = {
    RoleType.super_admin: set(RoleType),
    RoleType.admin: {RoleType.manager, RoleType.accountant, RoleType.security},
}


@router.get("/me")
async def me(current: User = Depends(get_current_user)):
    full = current.role.role_name in (RoleType.super_admin, RoleType.admin)
    pages = [
        p if isinstance(p, str) else p.get("key") for p in (current.role.pages or [])
    ]
    return {
        "role": current.role.role_name.value,
        "all_pages": full,
        "pages": [] if full else pages,
    }


@router.post("/create_user", status_code=201)
async def create_user(
    body: CreateUserRequest,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(RoleType.super_admin, RoleType.admin)),
):
    if body.role_name not in CAN_CREATE[current.role.role_name]:
        raise HTTPException(403, "You cannot create this role")

    email = body.email.lower()
    if await db.scalar(select(User).where(User.email == email)):
        raise HTTPException(409, "Email already registered")

    role = await db.scalar(select(Role).where(Role.role_name == body.role_name))
    temp_password = secrets.token_urlsafe(10)
    user = User(
        owner_id=current.owner_id,
        full_name=body.full_name,
        email=email,
        phone=body.phone,
        password_hash=hash_password(temp_password),
        role_id=role.role_id,
        must_change_password=True,
    )
    db.add(user)
    await db.commit()
    await db.refresh(user, ["role"])
    return {"user": UserOut.model_validate(user), "temporary_password": temp_password}


@router.post("/login", response_model=AuthResponse)
async def login(body: LoginRequest, db: AsyncSession = Depends(get_db)):
    user = await db.scalar(
        select(User)
        .options(selectinload(User.role))
        .where(User.email == body.email.lower())
    )
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password")
    if not user.is_active:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Account disabled")

    user.last_login_at = datetime.now(timezone.utc)
    tokens = await _issue_tokens(db, user)
    await db.commit()
    return AuthResponse(**tokens.model_dump(), user=UserOut.model_validate(user))


@router.post("/refresh", response_model=TokenResponse)
async def refresh(body: RefreshRequest, db: AsyncSession = Depends(get_db)):
    """Rotates the refresh token: the old one is revoked, a new pair is returned."""
    stored = await db.scalar(
        select(RefreshToken).where(
            RefreshToken.token_hash == hash_refresh_token(body.refresh_token)
        )
    )
    invalid = HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid refresh token")
    if stored is None:
        raise invalid
    if stored.revoked:
        for t in await db.scalars(
            select(RefreshToken).where(RefreshToken.user_id == stored.user_id)
        ):
            t.revoked = True
        await db.commit()
        raise invalid
    if stored.expires_at < datetime.now(timezone.utc):
        raise invalid
    user = await db.scalar(
        select(User).options(selectinload(User.role)).where(User.id == stored.user_id)
    )
    if user is None or not user.is_active:
        raise invalid
    stored.revoked = True
    tokens = await _issue_tokens(db, user)
    await db.commit()
    return tokens


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(body: LogoutRequest, db: AsyncSession = Depends(get_db)):
    stored = await db.scalar(
        select(RefreshToken).where(
            RefreshToken.token_hash == hash_refresh_token(body.refresh_token)
        )
    )
    if stored and not stored.revoked:
        stored.revoked = True
        await db.commit()


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT)
async def logout_all(
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    for t in await db.scalars(
        select(RefreshToken).where(
            RefreshToken.user_id == user.id, RefreshToken.revoked.is_(False)
        )
    ):
        t.revoked = True
    await db.commit()


@router.post("/change-password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(
    body: ChangePasswordRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "Current password is incorrect"
        )
    user.password_hash = hash_password(body.new_password)
    for t in await db.scalars(
        select(RefreshToken).where(
            RefreshToken.user_id == user.id, RefreshToken.revoked.is_(False)
        )
    ):
        t.revoked = True
    await db.commit()
