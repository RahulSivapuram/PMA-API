import asyncio
from datetime import date, datetime, timezone
from decimal import Decimal
from collections import defaultdict
from io import BytesIO
import os
import re
from uuid import uuid4
import boto3
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_roles
from calendar import monthrange
from decimal import Decimal, ROUND_HALF_UP
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.api.routes.tenants_router import _sniff
from app.api.routes.units_router import building_for
from app.database.session import get_db
from app.models.building import Building
from app.models.rent import RentDue, RentPayment
from app.models.role import RoleType
from app.models.tenants import Tenant, TenantStatus
from app.models.unit import Unit
from app.models.user import User
from app.schemas.rent_schema import pay_out, scope, status_of
from botocore.config import Config
from dotenv import load_dotenv

router = APIRouter(prefix="/rentCollection", tags=["rentCollection"])
ROLES = (RoleType.super_admin, RoleType.admin, RoleType.manager, RoleType.accountant)

load_dotenv()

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


# -----------------helper functions------------------------------------
def due_date_for(t: Tenant, ym: str) -> date:
    y, m = map(int, _next_month(ym).split("-"))
    return date(y, m, min(t.rent_due_day, 28))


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


async def _due_for(db, due_id, current):
    d = await db.get(RentDue, due_id)
    if not d:
        raise HTTPException(404, "Due not found")
    await building_for(db, d.building_id, current)
    return d


def _next_month(ym: str) -> str:
    y, m = map(int, ym.split("-"))
    return f"{y + m // 12}-{m % 12 + 1:02d}"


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


# -------------------------------routes------------------------------------------


@router.get("/get_dues")
async def get_dues(
    building_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    active = (
        await db.scalars(
            scope(
                select(Tenant)
                .join(Building, Building.id == Tenant.building_id)
                .where(Tenant.status == TenantStatus.active),
                current,
                building_id,
            )
        )
    ).all()
    await ensure_dues(db, active)
    await db.commit()
    stmt = scope(
        # select(RentDue, Tenant.name, Tenant.mobile, Unit.unit_number, Building.name)
        select(
            RentDue,
            Tenant.name,
            Tenant.mobile,
            Unit.unit_number,
            Building.name,
            Tenant.security_deposit,
            Tenant.deposit_received,
        )
        .join(Tenant, Tenant.id == RentDue.tenant_id)
        .join(Unit, Unit.id == RentDue.unit_id)
        .join(Building, Building.id == RentDue.building_id)
        .where(Building.is_active.is_(True)),
        current,
        building_id,
    )
    rows = (await db.execute(stmt)).all()
    ids = [r[0].id for r in rows]
    paid = {}
    if ids:
        paid = dict(
            (
                await db.execute(
                    select(RentPayment.due_id, func.sum(RentPayment.amount))
                    .where(RentPayment.due_id.in_(ids))
                    .group_by(RentPayment.due_id)
                )
            ).all()
        )
    out = []
    for d, tn, mob, un, bn, security_deposit, deposit_received in rows:
        p = paid.get(d.id) or Decimal(0)
        deposit_pending = max(
            Decimal(0),
            (security_deposit or Decimal(0)) - (deposit_received or Decimal(0)),
        )
        out.append(
            {
                "id": d.id,
                "tenant_id": d.tenant_id,
                "building_id": d.building_id,
                "month": d.month,
                "kind": d.kind,
                "due_date": d.due_date,
                "amount": float(d.amount),
                "rent_amount": float(d.rent_amount or 0),
                "maintenance_amount": float(d.maintenance_amount or 0),
                "parking_amount": float(d.parking_amount or 0),
                "deposit_pending": float(deposit_pending),
                "last_reminder_at": d.last_reminder_at,
                "tenant_name": tn,
                "mobile": mob,
                "unit_number": un,
                "building_name": bn,
                "paid": float(p),
                "balance": float(d.amount - p),
                "status": status_of(d, p),
                "unit_id": d.unit_id,
                "raised_at": d.created_at,
                "expense_amount": float(d.expense_amount or 0),
                "utility_amount": float(d.utility_amount or 0),
            }
        )
    return out


@router.get("/get_receipts")
async def get_receipts(
    building_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    stmt = scope(
        select(
            RentPayment,
            RentDue,
            Tenant.name,
            Tenant.mobile,
            Unit.unit_number,
            Building.name,
        )
        .join(RentDue, RentDue.id == RentPayment.due_id)
        .join(Tenant, Tenant.id == RentDue.tenant_id)
        .join(Unit, Unit.id == RentDue.unit_id)
        .join(Building, Building.id == RentPayment.building_id)
        .order_by(RentPayment.id),
        current,
        building_id,
    )
    running, out = defaultdict(Decimal), []
    for p, d, tn, mob, un, bn in (await db.execute(stmt)).all():
        running[d.id] += p.amount
        out.append(
            {
                **pay_out(p),
                "tenant_name": tn,
                "mobile": mob,
                "unit_number": un,
                "building_name": bn,
                "kind": d.kind,
                "month": d.month,
                "balance_after": float(d.amount - running[d.id]),
                "tenant_id": d.tenant_id,
                "unit_id": d.unit_id,
                "created_at": p.created_at,
            }
        )
    return out


@router.post("/dues/{due_id}/payments", status_code=201)
async def record_payment(
    due_id: int,
    amount: Decimal = Form(...),
    paid_on: date = Form(...),
    mode: str = Form(...),
    reference: str | None = Form(None),
    receipt: UploadFile | None = File(None),
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    if amount <= 0:
        print("record_payment: ", amount, type(amount))
        raise HTTPException(400, "Amount must be greater than zero")

    if len(mode) > 30:
        raise HTTPException(400, "Payment mode is too long")

    d = await _due_for(db, due_id, current)

    if mode.strip().lower() == "cash" and current.role.role_name not in (
        RoleType.admin,
        RoleType.super_admin,
    ):
        raise HTTPException(
            status_code=403,
            detail="Only Admin and Super Admin can record cash payments.",
        )

    paid = await db.scalar(
        select(func.coalesce(func.sum(RentPayment.amount), 0)).where(
            RentPayment.due_id == d.id
        )
    )

    if amount > d.amount - paid:
        raise HTTPException(
            400,
            f"More than the balance of {d.amount - paid}",
        )

    # Validate receipt before creating payment
    data = None
    ext = None

    if receipt:
        data = await receipt.read(MAX_BYTES + 1)

        if len(data) > MAX_BYTES:
            raise HTTPException(413, "File is larger than 5 MB")

        ext = _sniff(data)

        if not ext:
            raise HTTPException(
                415,
                "Only PDF, JPG or PNG files are allowed",
            )

    p = RentPayment(
        due_id=d.id,
        building_id=d.building_id,
        amount=amount,
        paid_on=paid_on,
        mode=mode,
        reference=reference,
    )

    uploaded_path = None

    try:
        db.add(p)
        await db.flush()

        p.receipt_no = f"RCP-{p.id:05d}"

        if data is not None and ext:
            uploaded_path = f"payments/{p.id}/{uuid4().hex}{ext}"

            await asyncio.to_thread(
                s3.put_object,
                Bucket=BUCKET,
                Key=uploaded_path,
                Body=data,
                ContentType=MIME[ext],
            )

            p.receipt_path = uploaded_path
            p.receipt_file_name = (receipt.filename or "receipt")[:150]
            p.receipt_content_type = MIME[ext]
            p.receipt_size = len(data)

        await db.commit()

    except Exception:
        await db.rollback()

        if uploaded_path:
            await _delete(uploaded_path)

        raise

    return {
        "id": p.id,
        "receipt_no": p.receipt_no,
        "receipt_file_name": p.receipt_file_name,
        "has_receipt": bool(p.receipt_path),
    }


@router.get("/payments")
async def get_all_payments(
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    result = await db.scalars(
        select(RentPayment).order_by(RentPayment.paid_on.desc(), RentPayment.id.desc())
    )

    payments = result.all()

    return [
        {
            "id": p.id,
            "due_id": p.due_id,
            "building_id": p.building_id,
            "receipt_no": p.receipt_no,
            "amount": float(p.amount),
            "paid_on": p.paid_on,
            "mode": p.mode,
            "reference": p.reference,
            "receipt_sent_at": p.receipt_sent_at,
            "created_at": p.created_at,
            "updated_at": p.updated_at,
        }
        for p in payments
    ]


@router.post("/dues/{due_id}/remind")
async def mark_reminded(
    due_id: int,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    d = await _due_for(db, due_id, current)
    d.last_reminder_at = datetime.now(timezone.utc)
    await db.commit()
    return {"ok": True}


@router.post("/payments/{payment_id}/receipt_sent")
async def receipt_sent(
    payment_id: int,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    p = await db.get(RentPayment, payment_id)
    if not p:
        raise HTTPException(404, "Payment not found")
    await building_for(db, p.building_id, current)
    p.receipt_sent_at = datetime.now(timezone.utc)
    await db.commit()
    return {"ok": True}


@router.get("/receipts/{payment_id}")
async def get_receipt(
    payment_id: int,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    row = (
        await db.execute(
            select(
                RentPayment,
                RentDue,
                Tenant.name,
                Tenant.mobile,
                Unit.unit_number,
                Building.name,
            )
            .join(RentDue, RentDue.id == RentPayment.due_id)
            .join(Tenant, Tenant.id == RentDue.tenant_id)
            .join(Unit, Unit.id == RentDue.unit_id)
            .join(Building, Building.id == RentPayment.building_id)
            .where(RentPayment.id == payment_id)
        )
    ).first()
    if not row:
        raise HTTPException(404, "Receipt not found")
    p, d, tn, mob, un, bn = row
    await building_for(db, p.building_id, current)
    paid = await db.scalar(
        select(func.coalesce(func.sum(RentPayment.amount), 0)).where(
            RentPayment.due_id == d.id, RentPayment.id <= p.id
        )
    )
    return {
        **pay_out(p),
        "tenant_id": d.tenant_id,
        "unit_id": d.unit_id,
        "created_at": p.created_at,
        "tenant_name": tn,
        "mobile": mob,
        "unit_number": un,
        "building_name": bn,
        "kind": d.kind,
        "month": d.month,
        "due_amount": float(d.amount),
        "balance_after": float(d.amount - paid),
    }


@router.get("/payments/{payment_id}/receipt")
async def get_payment_receipt(
    payment_id: int,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    p = await db.get(RentPayment, payment_id)

    if not p:
        raise HTTPException(404, "Payment not found")

    await building_for(db, p.building_id, current)

    if not p.receipt_path:
        raise HTTPException(404, "No payment receipt uploaded")

    try:
        obj = await asyncio.to_thread(
            s3.get_object,
            Bucket=BUCKET,
            Key=p.receipt_path,
        )
        data = await asyncio.to_thread(obj["Body"].read)

    except Exception:
        raise HTTPException(404, "Could not retrieve payment receipt")

    return StreamingResponse(
        BytesIO(data),
        media_type=p.receipt_content_type or "application/octet-stream",
        headers={
            "Content-Disposition": (
                f'inline; filename="{p.receipt_file_name or "payment-receipt"}"'
            )
        },
    )
