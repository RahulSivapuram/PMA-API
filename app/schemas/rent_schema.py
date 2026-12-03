from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field

from app.models.building import Building
from app.models.rent import RentDue, RentPayment
from app.models.role import RoleType
from app.models.user import User


class PaymentIn(BaseModel):
    amount: Decimal = Field(gt=0)
    paid_on: date
    mode: str = Field(max_length=30)
    reference: str | None = Field(default=None, max_length=100)


class RaiseIn(BaseModel):
    month: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    building_id: int | None = None


def scope(stmt, current: User, building_id: int | None):
    if current.owner_id is not None:
        stmt = stmt.where(Building.owner_id == current.owner_id)
    if current.role.role_name == RoleType.manager:
        stmt = stmt.where(Building.manager_id == current.id)
    if building_id is not None:
        stmt = stmt.where(Building.id == building_id)
    return stmt


def status_of(due: RentDue, paid: Decimal) -> str:
    if paid >= due.amount:
        return "paid"
    if paid > 0:
        return "partial"
    return "overdue" if due.due_date < date.today() else "due"


def pay_out(p: RentPayment) -> dict:
    return {
        "id": p.id,
        "due_id": p.due_id,
        "building_id": p.building_id,
        "receipt_no": p.receipt_no,
        "amount": float(p.amount),
        "paid_on": p.paid_on,
        "mode": p.mode,
        "reference": p.reference,
        "receipt_sent_at": p.receipt_sent_at,
    }
