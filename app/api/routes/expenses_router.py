from datetime import date
from decimal import Decimal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_roles
from app.api.routes.units_router import building_for
from app.database.session import get_db
from app.models.building import Building
from app.models.expenses import Expense, ExpenseStatus
from app.models.role import RoleType
from app.models.user import User

router = APIRouter(prefix="/expenses", tags=["expenses"])

ROLES = (RoleType.super_admin, RoleType.admin, RoleType.manager, RoleType.accountant)


class ExpenseIn(BaseModel):
    building_id: int
    expense_date: date
    category: str = Field(max_length=50)
    amount: Decimal = Field(gt=0)
    vendor: str | None = Field(default=None, max_length=150)
    description: str | None = Field(default=None, max_length=500)
    bill_file_name: str | None = Field(default=None, max_length=255)
    status: ExpenseStatus = ExpenseStatus.paid
    paid_on: date | None = None
    payment_mode: str | None = Field(default=None, max_length=30)
    reference: str | None = Field(default=None, max_length=100)


def out(e: Expense) -> dict:
    return {
        "id": e.id,
        "code": f"EXP-{e.id:05d}",
        "building_id": e.building_id,
        "date": e.expense_date,
        "category": e.category,
        "amount": float(e.amount),
        "vendor": e.vendor,
        "description": e.description,
        "bill_file_name": e.bill_file_name,
        "status": e.status.value,
        "paid_on": e.paid_on,
        "payment_mode": e.payment_mode,
        "reference": e.reference,
    }


def check(b: ExpenseIn):
    if b.status == ExpenseStatus.paid and not b.paid_on:
        raise HTTPException(400, "Paid expenses need a paid date")


@router.get("/get_expenses")
async def get_expenses(
    building_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    stmt = (
        select(Expense)
        .join(Building, Building.id == Expense.building_id)
        .where(Building.is_active.is_(True))
        .order_by(Expense.expense_date.desc(), Expense.id.desc())
    )
    if current.owner_id is not None:
        stmt = stmt.where(Building.owner_id == current.owner_id)
    if current.role.role_name == RoleType.manager:
        stmt = stmt.where(Building.manager_id == current.id)
    if building_id is not None:
        stmt = stmt.where(Building.id == building_id)
    return [out(e) for e in (await db.scalars(stmt)).all()]


@router.post("/add_expense", status_code=201)
async def add_expense(
    body: ExpenseIn,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    await building_for(db, body.building_id, current)
    check(body)
    e = Expense(**body.model_dump())
    db.add(e)
    await db.commit()
    return out(e)


async def _get(db, expense_id, current) -> Expense:
    e = await db.get(Expense, expense_id)
    if not e:
        raise HTTPException(404, "Expense not found")
    await building_for(db, e.building_id, current)
    return e


@router.put("/{expense_id}")
async def update_expense(
    expense_id: int,
    body: ExpenseIn,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    e = await _get(db, expense_id, current)
    await building_for(db, body.building_id, current)
    check(body)
    for k, v in body.model_dump().items():
        setattr(e, k, v)
    await db.commit()
    return out(e)


@router.post("/{expense_id}/mark_paid")
async def mark_paid(
    expense_id: int,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    e = await _get(db, expense_id, current)
    if e.status == ExpenseStatus.paid:
        raise HTTPException(400, "Already paid")
    e.status = ExpenseStatus.paid
    e.paid_on = date.today()
    await db.commit()
    return out(e)
