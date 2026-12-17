from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.models.unit import UnitStatus


class UnitIn(BaseModel):
    unit_number: str = Field(max_length=30)
    floor_number: int = Field(ge=-10, le=200)

    unit_type: str | None = Field(default=None, max_length=50)

    monthly_rent: Decimal = Field(default=Decimal("0"), ge=0)
    maintenance_charge: Decimal = Field(default=Decimal("0"), ge=0)
    parking_fees: Decimal = Field(default=Decimal("0"), ge=0)

    deposit_months: int = Field(default=0)

    status: Literal["vacant", "maintenance"] = "vacant"

    security_deposit: Decimal = Field(default=Decimal("0"), ge=0)

    furnishing: str | None = Field(default=None, max_length=80)

    @field_validator("unit_number")
    @classmethod
    def not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("must not be empty")
        return v


class UnitsCreateRequest(BaseModel):
    units: list[UnitIn] = Field(min_length=1, max_length=500)


class FloorCreate(BaseModel):
    from_floor: int
    to_floor: int

    @model_validator(mode="after")
    def validate_range(self):
        if self.from_floor > self.to_floor:
            raise ValueError("from_floor must be less than or equal to to_floor")
        return self


class UnitUpdateRequest(BaseModel):
    unit_number: str | None = Field(None, min_length=1)
    unit_type: str | None = None
    monthly_rent: Decimal | None = Field(None, ge=0)
    maintenance_charge: Decimal | None = Field(None, ge=0)
    parking_fees: Decimal | None = Field(None, ge=0)
    deposit_months: int | None = Field(None, ge=0)
    status: UnitStatus | None = None
