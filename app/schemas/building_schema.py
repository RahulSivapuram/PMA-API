from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.building import BuildingType

CardColor = Literal["pink", "blue", "orange", "purple"]


class BuildingCreateRequest(BaseModel):
    name: str = Field(max_length=150)
    building_type: BuildingType = BuildingType.residential
    location: str = Field(max_length=255)
    floors: int = Field(default=1, ge=1, le=200)
    card_color: CardColor = "pink"
    amenities: list[str] = Field(default_factory=list)
    owner_id: int | None = None
    manager_id: int | None = None

    @field_validator("name", "location")
    @classmethod
    def not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("must not be empty")
        return v

    @field_validator("amenities")
    @classmethod
    def clean_amenities(cls, v: list[str]) -> list[str]:
        seen, out = set(), []
        for a in v:
            a = a.strip()[:50]
            if a and a.lower() not in seen:
                seen.add(a.lower())
                out.append(a)
        return out


class BuildingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    name: str
    building_type: BuildingType
    location: str
    card_color: str
    amenities: list[str]
    is_active: bool
    total_floors: int
    total_units: int
    occupied_units: int
    occupancy_pct: Decimal
    manager_id: int | None
    manager_name: str | None = None


class BuildingListOut(BaseModel):
    total_buildings: int
    total_units: int
    occupied_units: int
    items: list[BuildingOut]


class FloorOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    floor_number: int
    label: str


class BuildingUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2)
    building_type: BuildingType | None = None
    location: str | None = None
    manager_id: int | None = None
    amenities: list[str] | None = None
