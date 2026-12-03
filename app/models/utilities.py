from datetime import date
from decimal import Decimal
import enum
from sqlalchemy.orm import Mapped, mapped_column, relationship, Session
from pydantic import BaseModel, Field
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Numeric,
    String,
    UniqueConstraint,
)

from app.database.base import Base, TimestampMixin
from app.models.building import _enum


class MeterKind(str, enum.Enum):
    electricity = "electricity"
    water = "water"


class Meter(Base, TimestampMixin):
    __tablename__ = "meters"
    __table_args__ = (UniqueConstraint("unit_id", "kind", name="uq_meter_unit_kind"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    serial: Mapped[str] = mapped_column(
        String(30), unique=True, nullable=False
    )  # MTR-0011
    name: Mapped[str] = mapped_column(String(80), nullable=False)  # TS-A101
    building_id: Mapped[int] = mapped_column(
        ForeignKey("buildings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    unit_id: Mapped[int | None] = mapped_column(
        ForeignKey("units.id", ondelete="CASCADE"), index=True
    )  # NULL = common area
    kind: Mapped[MeterKind] = mapped_column(_enum(MeterKind), nullable=False)
    rate_per_unit: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    fixed_charge: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), nullable=False, default=0
    )
    opening_reading: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=0
    )
    unit = relationship("Unit")
    readings = relationship(
        "MeterReading",
        back_populates="meter",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class MeterReading(Base, TimestampMixin):
    __tablename__ = "meter_readings"
    __table_args__ = (
        UniqueConstraint("meter_id", "period", name="uq_reading_meter_period"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    meter_id: Mapped[int] = mapped_column(
        ForeignKey("meters.id", ondelete="CASCADE"), nullable=False, index=True
    )
    period: Mapped[date] = mapped_column(Date, nullable=False)  # 1st of month
    previous_reading: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    current_reading: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    charge: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    billed_to: Mapped[str] = mapped_column(String(10), nullable=False)  # tenant | owner
    tenant_name: Mapped[str | None] = mapped_column(String(150))
    billed_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    meter = relationship("Meter", back_populates="readings")


class MeterIn(BaseModel):
    buildingId: int
    kind: MeterKind
    name: str = Field(min_length=1)
    serial: str = Field(min_length=1)
    unitId: int | None = None
    ratePerUnit: Decimal = Field(gt=0)
    fixedCharge: Decimal = Field(default=0, ge=0)
    openingReading: Decimal = Field(ge=0)


class BillIn(BaseModel):
    month: str  # "2026-10"
    reading: Decimal = Field(ge=0)
