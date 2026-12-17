from datetime import date
from decimal import Decimal

from sqlalchemy import Index, text
from sqlalchemy import Date, ForeignKey, Index, Numeric, String, select, text
from app.database.base import Base, TimestampMixin
from sqlalchemy.orm import Mapped, mapped_column, relationship


class Reservation(Base, TimestampMixin):
    __tablename__ = "reservations"
    __table_args__ = (
        Index(
            "uq_active_reservation",
            "unit_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    building_id: Mapped[int] = mapped_column(ForeignKey("buildings.id"), index=True)
    unit_id: Mapped[int] = mapped_column(ForeignKey("units.id"))
    name: Mapped[str] = mapped_column(String(150))
    mobile: Mapped[str] = mapped_column(String(10))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    mode: Mapped[str] = mapped_column(String(30))
    paid_on: Mapped[date] = mapped_column(Date)
    valid_until: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20), default="active")
    forfeited_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    proof_path: Mapped[str | None] = mapped_column(String(255))
    proof_name: Mapped[str | None] = mapped_column(String(150))
