from datetime import date
from decimal import Decimal

from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column, relationship
import enum
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    Enum,
    ForeignKey,
    Integer,
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
    text,
)
from app.database.base import Base, TimestampMixin


class BuildingType(str, enum.Enum):
    residential = "residential"
    commercial = "commercial"
    mixed_use = "mixed_use"


def _enum(py_enum: type[enum.Enum]) -> Enum:
    return Enum(
        py_enum,
        native_enum=False,
        length=20,
        values_callable=lambda e: [m.value for m in e],
    )


class Building(Base, TimestampMixin):
    __tablename__ = "buildings"
    __table_args__ = (
        UniqueConstraint("owner_id", "name", name="uq_buildings_owner_name"),
        CheckConstraint(
            "occupied_units <= total_units", name="ck_buildings_occupied_lte_total"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(
        String(20), unique=True, nullable=False
    )  # BLD-0004

    owner_id: Mapped[int] = mapped_column(
        ForeignKey("owners.id", ondelete="RESTRICT"), nullable=False, index=True
    )

    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )

    name: Mapped[str] = mapped_column(String(150), nullable=False)
    building_type: Mapped[BuildingType] = mapped_column(
        _enum(BuildingType),
        nullable=False,
        default=BuildingType.residential,
        server_default=BuildingType.residential.value,
    )
    location: Mapped[str] = mapped_column(String(255), nullable=False)
    card_color: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pink", server_default="pink"
    )
    amenities: Mapped[list[str]] = mapped_column(
        ARRAY(String(50)), nullable=False, default=list, server_default=text("'{}'")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )

    total_floors: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    total_units: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    occupied_units: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    occupancy_pct: Mapped[Decimal] = mapped_column(
        Numeric(5, 2),
        Computed(
            "CASE WHEN total_units = 0 THEN 0 "
            "ELSE ROUND(occupied_units * 100.0 / total_units, 2) END",
            persisted=True,
        ),
    )
    manager_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )

    manager = relationship("User", foreign_keys=[manager_id])

    owner = relationship("Owner", back_populates="buildings")
    floors = relationship(
        "Floor",
        back_populates="building",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="Floor.floor_number.desc()",
    )
    units = relationship(
        "Unit",
        back_populates="building",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    monthly_stats = relationship(
        "BuildingMonthlyStat",
        back_populates="building",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    user = relationship("User", foreign_keys=[user_id], back_populates="buildings")
    manager = relationship(
        "User", foreign_keys=[manager_id], back_populates="managed_buildings"
    )


class Floor(Base, TimestampMixin):
    """0 = ground floor, negative = basements, positive = upper floors."""

    __tablename__ = "floors"
    __table_args__ = (
        UniqueConstraint(
            "building_id", "floor_number", name="uq_floors_building_number"
        ),
        UniqueConstraint("building_id", "id", name="uq_floors_building_id_id"),
        CheckConstraint(
            "floor_number BETWEEN -10 AND 200", name="ck_floors_number_range"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    building_id: Mapped[int] = mapped_column(
        ForeignKey("buildings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    floor_number: Mapped[int] = mapped_column(SmallInteger, nullable=False)

    building = relationship("Building", back_populates="floors")
    units = relationship(
        "Unit", back_populates="floor", viewonly=True, order_by="Unit.unit_number"
    )

    @property
    def label(self) -> str:
        if self.floor_number == 0:
            return "Ground floor"
        if self.floor_number < 0:
            return f"Basement {abs(self.floor_number)}"
        return f"Floor {self.floor_number}"


class BuildingMonthlyStat(Base, TimestampMixin):
    """One row per building per month. Feeds the 'Rent collected' and 'Net income' cards."""

    __tablename__ = "building_monthly_stats"
    __table_args__ = (
        UniqueConstraint("building_id", "month", name="uq_bms_building_month"),
        CheckConstraint(
            "rent_collected <= rent_expected", name="ck_bms_collected_lte_expected"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    building_id: Mapped[int] = mapped_column(
        ForeignKey("buildings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    month: Mapped[date] = mapped_column(
        Date, nullable=False
    )  # always the 1st: 2026-11-01

    rent_expected: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=0, server_default="0"
    )
    rent_collected: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=0, server_default="0"
    )
    expenses: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=0, server_default="0"
    )

    rent_pending: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), Computed("rent_expected - rent_collected", persisted=True)
    )
    net_income: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), Computed("rent_collected - expenses", persisted=True)
    )

    building = relationship("Building", back_populates="monthly_stats")
