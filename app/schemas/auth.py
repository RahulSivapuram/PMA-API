from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models.role import RoleType
from app.models.user import Role


class CreateUserRequest(BaseModel):
    full_name: str = Field(min_length=2, max_length=150)
    email: EmailStr
    phone: str | None = None
    role_name: RoleType
    building_ids: list[int] = []


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class RefreshRequest(BaseModel):
    refresh_token: str


class LogoutRequest(BaseModel):
    refresh_token: str


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str = Field(min_length=8, max_length=72)


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class RoleOut(BaseModel):
    role_id: int
    role_name: RoleType
    buildings: list[int]
    pages: list[str]

    model_config = ConfigDict(from_attributes=True)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    owner_id: int | None
    full_name: str
    email: EmailStr
    phone: str | None
    role: RoleOut
    is_active: bool


class AuthResponse(TokenResponse):
    user: UserOut
