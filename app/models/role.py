import enum

from sqlalchemy import Enum, Integer, String
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


class RoleType(str, enum.Enum):
    super_admin = "super_admin"
    admin = "admin"
    manager = "manager"
    accountant = "accountant"
    security = "security"


class Role(Base):

    __tablename__ = "roles"

    role_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    role_name: Mapped[RoleType] = mapped_column(
        Enum(RoleType, name="role_type"), unique=True, nullable=False
    )

    buildings: Mapped[list[int]] = mapped_column(
        ARRAY(Integer), default=list, nullable=False
    )

    pages: Mapped[list[str]] = mapped_column(
        ARRAY(String(100)), default=list, nullable=False
    )

    users = relationship("User", back_populates="role")
