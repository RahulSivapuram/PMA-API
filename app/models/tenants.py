from datetime import date
from decimal import Decimal
import enum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy import Date, ForeignKey, Index, Integer, Numeric, SmallInteger, String
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.database.base import Base, TimestampMixin
from app.models.building import _enum


class TenantStatus(str, enum.Enum):
    draft = "draft"
    active = "active"
    ended = "ended"


class Tenant(Base, TimestampMixin):
    __tablename__ = "tenants"
    __table_args__ = (Index("ix_tenants_building_status", "building_id", "status"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    building_id: Mapped[int] = mapped_column(
        ForeignKey("buildings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    unit_id: Mapped[int] = mapped_column(
        ForeignKey("units.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    mobile: Mapped[str] = mapped_column(String(10), nullable=False)
    id_type: Mapped[str | None] = mapped_column(String(30))
    id_number: Mapped[str | None] = mapped_column(String(50))
    lease_start: Mapped[date] = mapped_column(Date, nullable=False)
    lease_end: Mapped[date] = mapped_column(Date, nullable=False)
    ended_on: Mapped[date | None] = mapped_column(Date)
    monthly_rent: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    maintenance_charge: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=0
    )

    parking_charge: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=0, server_default="0"
    )
    rent_due_day: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=5)
    annual_hike_pct: Mapped[Decimal] = mapped_column(
        Numeric(5, 2), nullable=False, default=0
    )
    security_deposit: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=0
    )
    deposit_received: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=0
    )
    deposit_mode: Mapped[str | None] = mapped_column(String(30))
    deposit_date: Mapped[date | None] = mapped_column(Date)
    documents: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    status: Mapped[TenantStatus] = mapped_column(
        _enum(TenantStatus), nullable=False, default=TenantStatus.draft
    )
    deposit_refund: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    refund_paid_on: Mapped[date | None] = mapped_column(Date)
    refund_mode: Mapped[str | None] = mapped_column(String(30))
    refund_reference: Mapped[str | None] = mapped_column(String(100))
