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
