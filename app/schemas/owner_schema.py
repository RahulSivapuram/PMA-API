from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class AddOwnerRequest(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    legal_name: str | None = Field(default=None, max_length=200)
    contact_person: str | None = Field(default=None, max_length=120)

    phone: str | None = Field(default=None, max_length=20)
    email: EmailStr | None = None

    gstin: str | None = Field(default=None, min_length=15, max_length=15)
    pan: str | None = Field(default=None, min_length=10, max_length=10)

    address: str | None = None
    city: str | None = Field(default=None, max_length=100)

    rent_due_day: int = Field(default=5, ge=1, le=31)
    late_fee: Decimal = Field(default=Decimal("0"), ge=0)

    upi_id: str | None = Field(default=None, max_length=100)
    whatsapp_number: str | None = Field(default=None, max_length=20)

    theme: str = Field(default="crimson", max_length=30)
    is_active: bool = True


class OwnerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    legal_name: str | None = None
    contact_person: str | None = None
    phone: str | None = None
    email: str | None = None
    gstin: str | None = None
    pan: str | None = None
    address: str | None = None
    city: str | None = None
    rent_due_day: int
    late_fee: float
    upi_id: str | None = None
    whatsapp_number: str | None = None
    theme: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


class OwnerWithCountsOut(OwnerOut):
    total_buildings: int = 0
    total_units: int = 0
    total_users: int = 0
