from pydantic import BaseModel, ConfigDict, EmailStr, Field
from sqlalchemy import Boolean, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, TimestampMixin


class Owner(Base, TimestampMixin):
    """Owner / company. Matches the 'Owner settings' screen."""

    __tablename__ = "owners"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    legal_name: Mapped[str | None] = mapped_column(String(200))
    contact_person: Mapped[str | None] = mapped_column(String(120))
    phone: Mapped[str | None] = mapped_column(String(20))
    email: Mapped[str | None] = mapped_column(String(255))
    gstin: Mapped[str | None] = mapped_column(String(15))
    pan: Mapped[str | None] = mapped_column(String(10))
    address: Mapped[str | None] = mapped_column(Text)
    city: Mapped[str | None] = mapped_column(String(100))

    rent_due_day: Mapped[int] = mapped_column(Integer, default=5, server_default="5")
    late_fee: Mapped[float] = mapped_column(
        Numeric(10, 2), default=0, server_default="0"
    )
    upi_id: Mapped[str | None] = mapped_column(String(100))
    whatsapp_number: Mapped[str | None] = mapped_column(String(20))
    theme: Mapped[str] = mapped_column(
        String(30), default="crimson", server_default="crimson"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true"
    )

    users = relationship("User", back_populates="owner")
    buildings = relationship("Building", back_populates="owner")


class OwnerSettings(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    name: str = Field(min_length=1, max_length=150)
    legal_name: str | None = None
    contact_person: str | None = None
    phone: str | None = Field(None, pattern=r"^\d{10}$")
    email: EmailStr | None = None
    gstin: str | None = Field(None, pattern=r"^\d{2}[A-Z]{5}\d{4}[A-Z][A-Z\d]Z[A-Z\d]$")
    pan: str | None = Field(None, pattern=r"^[A-Z]{5}\d{4}[A-Z]$")
    address: str | None = None
    city: str | None = None
    rent_due_day: int = Field(5, ge=1, le=28)
    late_fee: float = Field(0, ge=0)
    upi_id: str | None = None
    whatsapp_number: str | None = Field(None, pattern=r"^\d{10}$")
    theme: str = Field("crimson", pattern=r"^([a-z]+|#[0-9a-fA-F]{6})$")
