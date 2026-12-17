from datetime import date
from decimal import Decimal
import enum

from sqlalchemy import Boolean, Date, ForeignKey, Index, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, TimestampMixin
from app.models.building import _enum


class ExpenseStatus(str, enum.Enum):
    paid = "paid"
    unpaid = "unpaid"


class Expense(Base, TimestampMixin):
    __tablename__ = "expenses"
    __table_args__ = (
        Index("ix_expenses_building_date", "building_id", "expense_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    building_id: Mapped[int] = mapped_column(
        ForeignKey("buildings.id", ondelete="CASCADE"), index=True
    )
    expense_date: Mapped[date] = mapped_column(Date)
    category: Mapped[str] = mapped_column(String(50))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    vendor: Mapped[str | None] = mapped_column(String(150))
    description: Mapped[str | None] = mapped_column(String(500))
    bill_file_name: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[ExpenseStatus] = mapped_column(
        _enum(ExpenseStatus), default=ExpenseStatus.paid
    )
    paid_on: Mapped[date | None] = mapped_column(Date)
    payment_mode: Mapped[str | None] = mapped_column(String(30))
    reference: Mapped[str | None] = mapped_column(String(100))

    bill_path: Mapped[str | None] = mapped_column(String(500))

    bill_file_name: Mapped[str | None] = mapped_column(String(150))
    bill_content_type: Mapped[str | None] = mapped_column(String(50))
    split_to_tenants: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )


class ExpenseSplit(Base, TimestampMixin):
    __tablename__ = "expense_splits"
    id: Mapped[int] = mapped_column(primary_key=True)
    expense_id: Mapped[int] = mapped_column(
        ForeignKey("expenses.id", ondelete="CASCADE"), index=True
    )
    due_id: Mapped[int] = mapped_column(
        ForeignKey("rent_dues.id", ondelete="CASCADE"), index=True
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
