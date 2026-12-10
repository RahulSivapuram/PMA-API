from decimal import Decimal
import enum

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, TimestampMixin
from app.models.building import _enum


class UnitStatus(str, enum.Enum):
    occupied = "occupied"
    vacant = "vacant"
    maintenance = "maintenance"


class Unit(Base, TimestampMixin):
    __tablename__ = "units"
    __table_args__ = (
        UniqueConstraint("building_id", "unit_number", name="uq_units_building_number"),
        ForeignKeyConstraint(
            ["building_id", "floor_id"],
            ["floors.building_id", "floors.id"],
            ondelete="CASCADE",
            name="fk_units_building_floor",
        ),
        CheckConstraint(
            "monthly_rent >= 0 AND maintenance_charge >= 0",
            name="ck_units_amounts_nonneg",
        ),
        Index("ix_units_building_status", "building_id", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    building_id: Mapped[int] = mapped_column(
        ForeignKey("buildings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    floor_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    furnishing: Mapped[str | None] = mapped_column(String(80))
    unit_number: Mapped[str] = mapped_column(String(30), nullable=False)
    unit_type: Mapped[str | None] = mapped_column(String(50))  # Office
    monthly_rent: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=0, server_default="0"
    )
    maintenance_charge: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=0, server_default="0"
    )
    parking_fees: Mapped[Decimal] = mapped_column(
        Numeric(12, 2),
        nullable=False,
        default=0,
        server_default="0",
    )

    deposit_months: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=2,
        server_default="2",
    )
    status: Mapped[UnitStatus] = mapped_column(
        _enum(UnitStatus),
        nullable=False,
        default=UnitStatus.vacant,
        server_default=UnitStatus.vacant.value,
    )

    tenant_id: Mapped[int | None] = mapped_column(Integer, index=True)
    security_deposit: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=0, server_default="0"
    )

    building = relationship("Building", back_populates="units")
    floor = relationship("Floor", back_populates="units", viewonly=True)

    CheckConstraint(
        """
    monthly_rent >= 0
    AND maintenance_charge >= 0
    AND parking_fees >= 0
    AND security_deposit >= 0
    AND deposit_months >= 1
    """,
        name="ck_units_amounts_nonneg",
    ),
