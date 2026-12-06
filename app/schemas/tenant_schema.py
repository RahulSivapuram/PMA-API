from datetime import date
from decimal import Decimal
import re
from typing import Any

from pydantic import BaseModel, Field, field_validator


class TenantUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=150)
    mobile: str | None = None
    email: str | None = None
    id_type: str | None = None
    id_number: str | None = None
    works_at: str | None = None
    occupants: int | None = Field(default=None, ge=1)
    lease_start: date | None = None
    lease_end: date | None = None
    monthly_rent: Decimal | None = Field(default=None, gt=0)
    maintenance_charge: Decimal | None = Field(default=None, ge=0)
    rent_due_day: int | None = Field(default=None, ge=1, le=28)
    annual_hike_pct: Decimal | None = Field(default=None, ge=0, le=100)
    security_deposit: Decimal | None = Field(default=None, ge=0)
    deposit_received: Decimal | None = Field(default=None, ge=0)
    deposit_mode: str | None = None
    deposit_date: date | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, v):
        if v is None:
            return v
        v = v.strip()
        if not v:
            raise ValueError("must not be empty")
        return v

    @field_validator("mobile")
    @classmethod
    def _mobile(cls, v):
        if v is not None and not re.fullmatch(r"\d{10}", v):
            raise ValueError("Mobile must be exactly 10 digits")
        return v


class DocFlag(BaseModel):
    key: str
    received: bool


class DocumentsIn(BaseModel):
    documents: list[DocFlag]


_CLEARABLE = {
    "email",
    "id_type",
    "id_number",
    "works_at",
    "deposit_mode",
    "deposit_date",
}
