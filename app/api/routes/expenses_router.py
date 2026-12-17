import asyncio
from calendar import monthrange
from datetime import date
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from io import BytesIO
import os
import re
from uuid import uuid4
from dotenv import load_dotenv
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.api.deps import require_roles
from app.api.routes.units_router import building_for
from app.database.session import get_db
from app.models.building import Building
from app.models.expenses import Expense, ExpenseSplit, ExpenseStatus
from app.models.rent import RentDue, RentPayment
from app.models.role import RoleType
from app.models.tenants import Tenant, TenantStatus
from app.models.user import User

import boto3
from botocore.config import Config

load_dotenv()

router = APIRouter(prefix="/expenses", tags=["expenses"])

ROLES = (RoleType.super_admin, RoleType.admin, RoleType.manager, RoleType.accountant)


s3 = boto3.client(
    "s3",
    region_name=os.getenv("AWS_REGION"),
    aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID"),
    aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY"),
    config=Config(signature_version="s3v4"),
)
BUCKET = os.getenv("S3_BUCKET")


def _delete(key: str):
    return asyncio.to_thread(s3.delete_object, Bucket=BUCKET, Key=key)


MAX_BYTES = 5 * 1024 * 1024
KEY_RE = re.compile(r"[a-z0-9_-]{1,40}")
MIME = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".png": "image/png"}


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


async def _get(db, expense_id, current) -> Expense:
    e = await db.get(Expense, expense_id)
    if not e:
        raise HTTPException(404, "Expense not found")
    await building_for(db, e.building_id, current)
    return e


def _sniff(data: bytes) -> str | None:
    """Detect the type from the file's first bytes, not the client's claim."""
    if data.startswith(b"%PDF"):
        return ".pdf"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    return None


def _next_month(ym: str) -> str:
    y, m = map(int, ym.split("-"))
    return f"{y + m // 12}-{m % 12 + 1:02d}"


async def ensure_dues(db, tenants: list[Tenant]) -> None:
    """Create missing Rent dues from lease start to the current month. Caller commits."""
    today_ym = date.today().strftime("%Y-%m")
    rows = []
    for t in tenants:
        ym = t.lease_start.strftime("%Y-%m")
        stop = min(today_ym, t.lease_end.strftime("%Y-%m"))
        while ym <= stop:
            rent, maintenance, parking = due_breakdown(t, ym)
            total = rent + maintenance + parking
            if total > 0:
                rows.append(
                    dict(
                        building_id=t.building_id,
                        unit_id=t.unit_id,
                        tenant_id=t.id,
                        month=ym,
                        kind="Rent",
                        amount=total,
                        rent_amount=rent,
                        maintenance_amount=maintenance,
                        parking_amount=parking,
                        due_date=due_date_for(t, ym),
                    )
                )

            ym = _next_month(ym)

    if rows:
        await db.execute(
            pg_insert(RentDue)
            .values(rows)
            .on_conflict_do_nothing(constraint="uq_due_tenant_month_kind")
        )


def due_date_for(t: Tenant, ym: str) -> date:
    y, m = map(int, _next_month(ym).split("-"))
    return date(y, m, min(t.rent_due_day, 28))


def due_breakdown(
    t: Tenant,
    ym: str,
    until: date | None = None,
) -> tuple[Decimal, Decimal, Decimal]:
    y, m = map(int, ym.split("-"))
    first = date(y, m, 1)
    last = date(y, m, monthrange(y, m)[1])

    start = max(first, t.lease_start)
    end = min(last, t.lease_end, until or last)

    if end < start:
        return Decimal(0), Decimal(0), Decimal(0)

    days = (end - start).days + 1

    rent = (t.monthly_rent * days / last.day).quantize(Decimal("1"), ROUND_HALF_UP)

    maintenance = t.maintenance_charge
    parking = t.parking_charge

    return rent, maintenance, parking


# --------------------------------------------------docs------------------------------------------
async def _read_bill(bill: UploadFile | None):
    if not bill:
        return None, None
    data = await bill.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "File is larger than 5 MB")
    ext = _sniff(data)
    if not ext:
        raise HTTPException(415, "Only PDF, JPG or PNG files are allowed")
    return data, ext


async def _upload_bill(e: Expense, bill, data, ext) -> str:
    key = f"expenses/{e.id}/{uuid4().hex}{ext}"
    await asyncio.to_thread(
        s3.put_object, Bucket=BUCKET, Key=key, Body=data, ContentType=MIME[ext]
    )
    e.bill_path, e.bill_file_name = key, (bill.filename or "bill")[:150]
    e.bill_content_type = MIME[ext]
    return key


async def _unsplit(db, e: Expense):
    splits = (
        await db.scalars(select(ExpenseSplit).where(ExpenseSplit.expense_id == e.id))
    ).all()
    for s in splits:
        d = await db.get(RentDue, s.due_id)
        paid = await db.scalar(
            select(func.coalesce(func.sum(RentPayment.amount), 0)).where(
                RentPayment.due_id == d.id
            )
        )
        if d.amount - s.amount < paid:
            raise HTTPException(
                400,
                f"Can't change this split: {d.month} rent is already paid "
                f"beyond the amount without it",
            )
        d.expense_amount = (d.expense_amount or 0) - s.amount
        d.amount -= s.amount
        await db.delete(s)
    await db.flush()


async def _split(db, e: Expense):
    ym = e.expense_date.strftime("%Y-%m")
    if ym > date.today().strftime("%Y-%m"):
        raise HTTPException(400, "Can't split an expense into a future month")
    tenants = (
        await db.scalars(
            select(Tenant).where(
                Tenant.building_id == e.building_id,
                Tenant.status == TenantStatus.active,
            )
        )
    ).all()
    await ensure_dues(db, tenants)
    await db.flush()
    dues = (
        await db.scalars(
            select(RentDue)
            .where(
                RentDue.building_id == e.building_id,
                RentDue.month == ym,
                RentDue.kind == "Rent",
                RentDue.tenant_id.in_([t.id for t in tenants]),
            )
            .order_by(RentDue.id)
        )
    ).all()
    if not dues:
        raise HTTPException(400, "No occupied units to split this expense across")
    n = len(dues)
    share = (e.amount / n).quantize(Decimal("0.01"), ROUND_DOWN)
    rest = e.amount - share * n
    for i, d in enumerate(dues):
        amt = share + (rest if i == n - 1 else 0)
        d.expense_amount = (d.expense_amount or 0) + amt
        d.amount += amt
        db.add(ExpenseSplit(expense_id=e.id, due_id=d.id, amount=amt))
    e.split_to_tenants = True


# -------------------------------------------routes-----------------------------------------------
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


# @router.post("/add_expense", status_code=201)
# async def add_expense(
#     body: ExpenseIn,
#     db: AsyncSession = Depends(get_db),
#     current: User = Depends(require_roles(*ROLES)),
# ):
#     await building_for(db, body.building_id, current)
#     check(body)
#     e = Expense(**body.model_dump())
#     db.add(e)
#     await db.commit()
#     return out(e)


# @router.put("/{expense_id}")
# async def update_expense(
#     expense_id: int,
#     body: ExpenseIn,
#     db: AsyncSession = Depends(get_db),
#     current: User = Depends(require_roles(*ROLES)),
# ):
#     e = await _get(db, expense_id, current)
#     await building_for(db, body.building_id, current)
#     check(body)
#     for k, v in body.model_dump().items():
#         setattr(e, k, v)
#     await db.commit()
#     return out(e)


@router.post("/add_expense", status_code=201)
async def add_expense(
    building_id: int = Form(...),
    expense_date: date = Form(...),
    category: str = Form(...),
    amount: Decimal = Form(...),
    vendor: str | None = Form(None),
    description: str | None = Form(None),
    status: str = Form("paid"),
    paid_on: date | None = Form(None),
    payment_mode: str | None = Form(None),
    reference: str | None = Form(None),
    split_to_tenants: bool = Form(False),
    bill: UploadFile | None = File(None),
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    await building_for(db, building_id, current)
    body = ExpenseIn(
        building_id=building_id,
        expense_date=expense_date,
        category=category,
        amount=amount,
        vendor=vendor,
        description=description,
        status=status,
        paid_on=paid_on,
        payment_mode=payment_mode,
        reference=reference,
    )
    check(body)
    data, ext = await _read_bill(bill)
    e = Expense(**body.model_dump())
    key = None
    try:
        db.add(e)
        await db.flush()
        if data:
            key = await _upload_bill(e, bill, data, ext)
        if split_to_tenants:
            await _split(db, e)
        await db.commit()
    except Exception:
        await db.rollback()
        if key:
            await _delete(key)
        raise
    return out(e)


@router.put("/{expense_id}")
async def update_expense(
    expense_id: int,
    building_id: int = Form(...),
    expense_date: date = Form(...),
    category: str = Form(...),
    amount: Decimal = Form(...),
    vendor: str | None = Form(None),
    description: str | None = Form(None),
    status: str = Form("paid"),
    paid_on: date | None = Form(None),
    payment_mode: str | None = Form(None),
    reference: str | None = Form(None),
    split_to_tenants: bool = Form(False),
    remove_bill: bool = Form(False),
    bill: UploadFile | None = File(None),
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    e = await _get(db, expense_id, current)
    await building_for(db, building_id, current)
    body = ExpenseIn(
        building_id=building_id,
        expense_date=expense_date,
        category=category,
        amount=amount,
        vendor=vendor,
        description=description,
        status=status,
        paid_on=paid_on,
        payment_mode=payment_mode,
        reference=reference,
    )
    check(body)
    data, ext = await _read_bill(bill)
    old_key, new_key = e.bill_path, None
    try:
        await _unsplit(db, e)  # reverse old share first
        for k, v in body.model_dump().items():
            setattr(e, k, v)
        e.split_to_tenants = False
        if data:
            new_key = await _upload_bill(e, bill, data, ext)
        elif remove_bill:
            e.bill_path = e.bill_file_name = e.bill_content_type = None
        if split_to_tenants:
            await _split(db, e)  # re-apply with new amount/month
        await db.commit()
    except Exception:
        await db.rollback()
        if new_key:
            await _delete(new_key)
        raise
    if old_key and old_key != e.bill_path:
        await _delete(old_key)
    return out(e)


@router.get("/{expense_id}/bill")
async def get_bill(
    expense_id: int,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    e = await _get(db, expense_id, current)
    if not e.bill_path:
        raise HTTPException(404, "No bill uploaded")
    obj = await asyncio.to_thread(s3.get_object, Bucket=BUCKET, Key=e.bill_path)
    data = await asyncio.to_thread(obj["Body"].read)
    return StreamingResponse(
        BytesIO(data),
        media_type=e.bill_content_type or "application/octet-stream",
        headers={
            "Content-Disposition": f'inline; filename="{e.bill_file_name or "bill"}"'
        },
    )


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
