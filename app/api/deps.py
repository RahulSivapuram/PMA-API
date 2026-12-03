from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from app.core.security import decode_access_token
from app.database.session import get_db
from app.models.role import RoleType
from app.models.user import Role, User

bearer_scheme = HTTPBearer(auto_error=False)


async def get_current_user(
    creds: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired token",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if creds is None:
        raise unauthorized
    payload = decode_access_token(creds.credentials)
    if payload is None:
        raise unauthorized
    user = await db.scalar(
        select(User)
        .options(selectinload(User.role))
        .where(User.id == int(payload["sub"]))
    )
    if user is None or not user.is_active:
        raise unauthorized
    return user


def require_roles(*roles: Role):

    def checker(user: User = Depends(get_current_user)) -> User:
        print("require_roles: ", roles, user.role.role_name)
        if user.role.role_name not in roles:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Not enough permissions")
        return user

    return checker
