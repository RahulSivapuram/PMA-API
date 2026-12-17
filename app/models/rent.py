from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy import ForeignKey, UniqueConstraint
from app.database.base import Base, TimestampMixin


class RentDue(Base, TimestampMixin):
    __tablename__ = "rent_dues"
    __table_args__ = (
        UniqueConstraint("tenant_id", "month", "kind", name="uq_due_tenant_month_kind"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    building_id: Mapped[int] = mapped_column(
        ForeignKey("buildings.id", ondelete="CASCADE"), index=True
    )
    unit_id: Mapped[int] = mapped_column(ForeignKey("units.id", ondelete="CASCADE"))
    tenant_id: Mapped[int] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), index=True
    )
    month: Mapped[str] = mapped_column(String(7), index=True)  # 2026-11
    kind: Mapped[str] = mapped_column(String(30), default="Rent")
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    rent_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0)
    maintenance_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0)
    parking_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0)
    due_date: Mapped[date] = mapped_column(Date)
    last_reminder_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expense_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), default=0, server_default="0"
    )
    utility_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), default=0, server_default="0"
    )


class RentPayment(Base, TimestampMixin):
    __tablename__ = "rent_payments"
    id: Mapped[int] = mapped_column(primary_key=True)
    due_id: Mapped[int] = mapped_column(
        ForeignKey("rent_dues.id", ondelete="CASCADE"), index=True
    )
    building_id: Mapped[int] = mapped_column(
        ForeignKey("buildings.id", ondelete="CASCADE"), index=True
    )
    receipt_no: Mapped[str | None] = mapped_column(String(30), unique=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    paid_on: Mapped[date] = mapped_column(Date)
    mode: Mapped[str] = mapped_column(String(30))
    reference: Mapped[str | None] = mapped_column(String(100))
    receipt_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    receipt_path: Mapped[str | None] = mapped_column(String(500))
    receipt_file_name: Mapped[str | None] = mapped_column(String(150))
    receipt_content_type: Mapped[str | None] = mapped_column(String(50))
    receipt_size: Mapped[int | None] = mapped_column(Integer)
