from pydantic import BaseModel, ConfigDict, EmailStr, Field, computed_field

from app.models.role import RoleType


class RoleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    role_id: int
    role_name: str
    buildings: list[int] = []
    pages: list[str] = []


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    full_name: str
    email: str
    phone: str | None
    is_active: bool
    role: RoleOut

    @computed_field
    @property
    def all_buildings(self) -> bool:
        return self.role.role_name == "Owner"


class UpdateUserRequest(BaseModel):
    full_name: str = Field(min_length=2, max_length=150)
    email: EmailStr
    phone: str = Field(min_length=10, max_length=20)


class UpdateUserRoleRequest(BaseModel):
    role_name: RoleType


class UpdateRoleRequest(BaseModel):
    buildings: list[int] = Field(default_factory=list)
    pages: list[str] = Field(default_factory=list)
