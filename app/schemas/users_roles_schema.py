from pydantic import BaseModel, ConfigDict, computed_field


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
