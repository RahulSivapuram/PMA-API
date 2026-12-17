import asyncio
from calendar import monthrange
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
import os
from typing import Any
import re
from uuid import uuid4
from fastapi import APIRouter, Depends, File, Form, HTTPException, Path, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from pathlib import Path as FilePath
from app.api.deps import require_roles
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.api.routes.units_router import building_for
from app.database.session import get_db
from app.models.building import Building
from app.models.rent import RentDue, RentPayment
from app.models.role import RoleType
from app.models.tenantexpensepayment import TenantExpense, TenantExpensePayment
from app.models.tenants import Tenant, TenantStatus
from app.models.unit import Unit, UnitStatus
from app.models.user import User
from app.schemas.tenant_schema import _CLEARABLE, DocumentsIn, TenantUpdate
from dotenv import load_dotenv
import boto3
from botocore.config import Config
from fastapi.responses import StreamingResponse

load_dotenv()


router = APIRouter(prefix="/tenants", tags=["tenants"])
ROLES = (RoleType.super_admin, RoleType.admin, RoleType.manager)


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


class TenantIn(BaseModel):
    unit_id: int
    activate: bool = False
    name: str = Field(max_length=150)
    mobile: str
    id_type: str | None = None
    id_number: str | None = None
    lease_start: date
    lease_end: date
    monthly_rent: Decimal = Field(gt=0)
    maintenance_charge: Decimal = Field(default=0, ge=0)
    parking_charge: Decimal | None = Field(default=None, ge=0)
    rent_due_day: int = Field(default=5, ge=1, le=28)
    security_deposit: Decimal = Field(default=0, ge=0)
    deposit_received: Decimal = Field(default=0, ge=0)
    deposit_mode: str | None = None
    deposit_date: date | None = None
    documents: list[dict[str, Any]] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def _name(cls, v):
        v = v.strip()
        if not v:
            raise ValueError("must not be empty")
        return v

    @field_validator("mobile")
    @classmethod
    def _mobile(cls, v):
        if not re.fullmatch(r"\d{10}", v):
            raise ValueError("Mobile must be exactly 10 digits")
        return v


class ExtraPayIn(BaseModel):
    amount: Decimal = Field(gt=0)
    mode: str = Field(max_length=30)
    reference: str | None = Field(default=None, max_length=100)


class RefundPaidIn(BaseModel):
    mode: str = Field(max_length=30)
    reference: str | None = Field(default=None, max_length=100)


# ---------------------------helper fucntions --------------------------------


def _sniff(data: bytes) -> str | None:
    """Detect the type from the file's first bytes, not the client's claim."""
    if data.startswith(b"%PDF"):
        return ".pdf"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    return None


def _public_docs(t: Tenant) -> list[dict]:
    return [
        {**{k: v for k, v in d.items() if k != "path"}, "hasFile": bool(d.get("path"))}
        for d in t.documents
    ]


def _out(t: Tenant, unit_number: str, building_name: str) -> dict:
    return {
        "id": t.id,
        "building_id": t.building_id,
        "building_name": building_name,
        "unit_id": t.unit_id,
        "unit_number": unit_number,
        "name": t.name,
        "mobile": t.mobile,
        "id_type": t.id_type,
        "id_number": t.id_number,
        "lease_start": t.lease_start,
        "lease_end": t.lease_end,
        "monthly_rent": float(t.monthly_rent),
        "maintenance_charge": float(t.maintenance_charge),
        "parking_charge": float(t.parking_charge),
        "rent_due_day": t.rent_due_day,
        "security_deposit": float(t.security_deposit),
        "deposit_received": float(t.deposit_received),
        "deposit_refund": float(t.deposit_refund or 0),
        "refund_paid_on": t.refund_paid_on,
        "refund_mode": t.refund_mode,
        "refund_reference": t.refund_reference,
        "deposit_mode": t.deposit_mode,
        "deposit_date": t.deposit_date,
        "documents": _public_docs(t),
        "status": t.status.value,
        "pending_amount": 0,
        "created_at": t.created_at.date(),
    }


async def _tenant_for(db: AsyncSession, tenant_id: int, current: User):
    t = await db.get(Tenant, tenant_id)
    if not t:
        raise HTTPException(404, "Tenant not found")
    await building_for(db, t.building_id, current)  # access check
    unit = await db.get(Unit, t.unit_id)
    return t, unit


def due_amount(t: Tenant, ym: str, until: date | None = None) -> Decimal:
    y, m = map(int, ym.split("-"))
    first, last = date(y, m, 1), date(y, m, monthrange(y, m)[1])
    start = max(first, t.lease_start)
    end = min(last, t.lease_end, until or last)
    if end < start:
        return Decimal(0)
    days = (end - start).days + 1
    rent = (t.monthly_rent * days / last.day).quantize(Decimal("1"), ROUND_HALF_UP)
    return rent + t.maintenance_charge + t.parking_charge


async def _detail(db: AsyncSession, t: Tenant, unit: Unit) -> dict:
    b = await db.get(Building, t.building_id)
    return _out(t, unit.number if False else unit.unit_number, b.name)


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


async def _settlement(db: AsyncSession, t: Tenant):
    spent = await db.scalar(
        select(func.coalesce(func.sum(TenantExpense.amount), 0)).where(
            TenantExpense.tenant_id == t.id
        )
    )
    extra = await db.scalar(
        select(func.coalesce(func.sum(TenantExpensePayment.amount), 0)).where(
            TenantExpensePayment.tenant_id == t.id
        )
    )
    owed = max(spent - t.deposit_received - extra, Decimal(0))
    refund = max(t.deposit_received - spent, Decimal(0))
    return spent, extra, owed, refund


RESYNC_FIELDS = {
    "lease_start",
    "lease_end",
    "rent_due_day",
    "monthly_rent",
    "maintenance_charge",
    "parking_charge",
}


async def resync_dues(db, t: Tenant, prices_only: bool = False) -> list[str]:
    """Recalculate this tenant's dues. Caller commits. Returns months skipped."""
    today_ym = date.today().strftime("%Y-%m")
    dues = (
        await db.scalars(
            select(RentDue).where(RentDue.tenant_id == t.id, RentDue.kind == "Rent")
        )
    ).all()
    if not dues:
        return []
    paid = dict(
        (
            await db.execute(
                select(RentPayment.due_id, func.sum(RentPayment.amount))
                .where(RentPayment.due_id.in_([d.id for d in dues]))
                .group_by(RentPayment.due_id)
            )
        ).all()
    )

    skipped = []
    for d in dues:
        if prices_only and d.month < today_ym:
            continue
        rent, mnt, prk = due_breakdown(t, d.month)
        total = rent + mnt + prk + (d.expense_amount or 0)
        p = paid.get(d.id) or Decimal(0)
        if total == 0 and p == 0:
            await db.delete(d)
        elif total < p:
            skipped.append(d.month)
        else:
            d.rent_amount, d.maintenance_amount, d.parking_amount = rent, mnt, prk
            d.amount = total
            d.due_date = due_date_for(t, d.month)
    return skipped


# -----------------------------------------routes---------------------------------------------------------------


@router.get("/get_tenants")
async def get_tenants(
    building_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    stmt = (
        select(Tenant, Unit.unit_number, Building.name)
        .join(Unit, Unit.id == Tenant.unit_id)
        .join(Building, Building.id == Tenant.building_id)
        .where(Building.is_active.is_(True))
        .order_by(Tenant.name)
    )
    if current.owner_id is not None:
        stmt = stmt.where(Building.owner_id == current.owner_id)
    if current.role.role_name == RoleType.manager:
        stmt = stmt.where(Building.manager_id == current.id)
    if building_id is not None:
        stmt = stmt.where(Building.id == building_id)
    return [_out(t, un, bn) for t, un, bn in (await db.execute(stmt)).all()]


@router.post("/{building_id}/add_tenant", status_code=201)
async def add_tenant(
    building_id: int,
    body: TenantIn,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    b = await building_for(db, building_id, current)
    unit = await db.get(Unit, body.unit_id)
    if not unit or unit.building_id != b.id:
        raise HTTPException(400, "Unit does not belong to this building")
    if body.lease_end <= body.lease_start:
        raise HTTPException(400, "Lease must end after it starts")
    if body.deposit_received > body.security_deposit:
        raise HTTPException(400, "Received deposit exceeds the deposit amount")
    if body.activate and unit.status != UnitStatus.vacant:
        raise HTTPException(409, f"Unit {unit.unit_number} is no longer vacant")

    data = body.model_dump(exclude={"activate"})
    if data.get("parking_charge") is None:
        data["parking_charge"] = unit.parking_fees
    data["documents"] = [
        {"key": d["key"], "received": bool(d.get("received"))}
        for d in body.documents
        if isinstance(d.get("key"), str) and KEY_RE.fullmatch(d["key"])
    ]
    t = Tenant(building_id=b.id, status=TenantStatus.draft, **data)
    db.add(t)
    await db.flush()
    if body.activate:
        t.status = TenantStatus.active
        unit.status = UnitStatus.occupied
        unit.tenant_id = t.id
    await db.commit()
    return {"id": t.id, "status": t.status.value}


@router.post("/{tenant_id}/activate")
async def activate_tenant(
    tenant_id: int,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    t, unit = await _tenant_for(db, tenant_id, current)
    if t.status != TenantStatus.draft:
        raise HTTPException(400, "Only a draft can be activated")
    if unit.status != UnitStatus.vacant:
        raise HTTPException(409, f"Unit {unit.unit_number} is no longer vacant")
    t.status = TenantStatus.active
    unit.status = UnitStatus.occupied
    unit.tenant_id = t.id

    await ensure_dues(db, [t])
    await db.commit()
    return {"status": "active"}


@router.get("/get_tenant/{tenant_id}")
async def get_tenant(
    tenant_id: int,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    t, unit = await _tenant_for(db, tenant_id, current)
    return await _detail(db, t, unit)


@router.put("/{tenant_id}/update_tenant")
async def update_tenant(
    tenant_id: int,
    body: TenantUpdate,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    t, unit = await _tenant_for(db, tenant_id, current)
    if t.status == TenantStatus.ended:
        raise HTTPException(400, "An ended lease cannot be edited")

    data = {
        k: v
        for k, v in body.model_dump(exclude_unset=True).items()
        if v is not None or k in _CLEARABLE
    }

    # Validate the final values before touching the row
    start = data.get("lease_start", t.lease_start)
    end = data.get("lease_end", t.lease_end)
    dep = data.get("security_deposit", t.security_deposit)
    got = data.get("deposit_received", t.deposit_received)
    dep_date = data["deposit_date"] if "deposit_date" in data else t.deposit_date
    if end <= start:
        raise HTTPException(400, "Lease must end after it starts")
    if got > dep:
        raise HTTPException(400, "Received deposit exceeds the deposit amount")
    if got > 0 and not dep_date:
        raise HTTPException(400, "Enter the date the deposit was received")

    for k, v in data.items():
        setattr(t, k, v)

        lease_changed = any(
            k in data and getattr(t, k) != data[k]
            for k in ("lease_start", "lease_end", "rent_due_day")
        )
    for k, v in data.items():
        setattr(t, k, v)

    if data.keys() & RESYNC_FIELDS:
        await resync_dues(db, t, prices_only=not lease_changed)

    await db.commit()
    await db.refresh(t)
    return await _detail(db, t, unit)


# ---------------------------------------------------- documents-------------------------------------------------------
@router.put("/{tenant_id}/documents")
async def update_documents(
    tenant_id: int,
    body: DocumentsIn,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    t, _ = await _tenant_for(db, tenant_id, current)
    flags = {f.key: f.received for f in body.documents if KEY_RE.fullmatch(f.key)}
    docs = [dict(d) for d in t.documents]
    for d in docs:
        if d["key"] in flags:
            d["received"] = flags[d["key"]] or bool(d.get("path"))
    known = {d["key"] for d in docs}
    docs += [{"key": k, "received": v} for k, v in flags.items() if k not in known]
    t.documents = docs
    await db.commit()
    return {"documents": _public_docs(t)}


@router.post("/{tenant_id}/documents/{key}")
async def upload_document(
    tenant_id: int,
    key: str,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    if not KEY_RE.fullmatch(key):
        raise HTTPException(400, "Invalid document key")
    t, _ = await _tenant_for(db, tenant_id, current)
    if t.status == TenantStatus.ended:
        raise HTTPException(400, "An ended lease cannot be edited")

    if key == "deposit_receipt":
        if t.security_deposit <= 0 or t.deposit_received < t.security_deposit:
            raise HTTPException(
                400,
                "The full security deposit must be received before uploading its receipt.",
            )

    data = await file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "File is larger than 5 MB")
    ext = _sniff(data)
    if not ext:
        raise HTTPException(415, "Only PDF, JPG or PNG files are allowed")

    rel = f"tenant_{t.id}/{uuid4().hex}{ext}"
    await asyncio.to_thread(
        s3.put_object, Bucket=BUCKET, Key=rel, Body=data, ContentType=MIME[ext]
    )

    entry = {
        "key": key,
        "received": True,
        "fileName": (file.filename or key)[:150],
        "path": rel,
        "size": len(data),
    }
    docs = [dict(d) for d in t.documents]
    old = next((d for d in docs if d["key"] == key), None)
    old_path = old.get("path") if old else None
    if old:
        old.update(entry)
    else:
        docs.append(entry)
    t.documents = docs
    try:
        await db.commit()
    except Exception:
        await _delete(rel)
        raise
    if old_path:
        await _delete(old_path)
    return {"documents": _public_docs(t)}


def _stored(t: Tenant, key: str) -> dict | None:
    return next((d for d in t.documents if d.get("key") == key and d.get("path")), None)


@router.get("/{tenant_id}/documents/{key}/file")
async def download_document(
    tenant_id: int,
    key: str,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    t, _ = await _tenant_for(db, tenant_id, current)
    d = _stored(t, key)
    if not d:
        raise HTTPException(404, "File not found")
    try:
        obj = await asyncio.to_thread(s3.get_object, Bucket=BUCKET, Key=d["path"])
    except s3.exceptions.NoSuchKey:
        raise HTTPException(404, "File not found")
    return StreamingResponse(
        obj["Body"].iter_chunks(),
        media_type=MIME.get(FilePath(d["path"]).suffix),
        headers={"Content-Disposition": f'inline; filename="{d.get("fileName", key)}"'},
    )


@router.delete("/{tenant_id}/documents/{key}/file")
async def remove_document_file(
    tenant_id: int,
    key: str,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    t, _ = await _tenant_for(db, tenant_id, current)
    d = _stored(t, key)
    if not d:
        raise HTTPException(404, "File not found")
    old_path = d["path"]
    t.documents = [
        (
            {k: v for k, v in x.items() if k not in ("path", "fileName", "size")}
            if x.get("key") == key
            else x
        )
        for x in t.documents
    ]
    await db.commit()
    await _delete(old_path)
    # (UPLOAD_DIR / old_path).unlink(missing_ok=True)
    return {"documents": _public_docs(t)}


# -----------------------------------end lease routes ---------------------------------------------------------------


@router.post("/{tenant_id}/refund_paid")
async def refund_paid(
    tenant_id: int,
    body: RefundPaidIn,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    t, _ = await _tenant_for(db, tenant_id, current)
    if t.status != TenantStatus.ended or not t.deposit_refund:
        raise HTTPException(400, "No refund to record")
    if t.refund_paid_on:
        raise HTTPException(400, "Refund already recorded")
    t.refund_paid_on = date.today()
    t.refund_mode = body.mode
    t.refund_reference = body.reference
    await db.commit()
    return {"ok": True}


@router.post("/{tenant_id}/end_lease")
async def end_lease(
    tenant_id: int,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    t, unit = await _tenant_for(db, tenant_id, current)
    if t.status == TenantStatus.ended:
        raise HTTPException(400, "Lease already ended")

    today = date.today()
    ym = today.strftime("%Y-%m")
    cur = await db.scalar(
        select(RentDue).where(
            RentDue.tenant_id == t.id, RentDue.month == ym, RentDue.kind == "Rent"
        )
    )
    if cur:
        cur.amount = due_amount(t, ym, until=today)
        await db.flush()

    dues = await db.scalar(
        select(func.coalesce(func.sum(RentDue.amount), 0)).where(
            RentDue.tenant_id == t.id
        )
    )
    paid = await db.scalar(
        select(func.coalesce(func.sum(RentPayment.amount), 0))
        .join(RentDue, RentDue.id == RentPayment.due_id)
        .where(RentDue.tenant_id == t.id)
    )
    if dues - paid > 0:
        pending = dues - paid
        await db.commit()
        raise HTTPException(
            400,
            f"₹{pending:,.0f} is still pending (rent or other charges). Clear all dues before ending the lease.",
        )

    if t.deposit_received < t.security_deposit:
        raise HTTPException(
            400,
            f"Security deposit is not fully received (₹{t.security_deposit - t.deposit_received:,.0f} pending). Collect it before ending the lease.",
        )

    _, _, owed, refund = await _settlement(db, t)
    if owed > 0:
        raise HTTPException(
            400,
            f"Expenses exceed the deposit. Collect ₹{owed:,.0f} from the tenant before ending the lease.",
        )
    t.deposit_refund = refund

    if t.status == TenantStatus.active and unit and unit.tenant_id == t.id:
        unit.status = UnitStatus.vacant
        unit.tenant_id = None
    t.status = TenantStatus.ended
    t.ended_on = today
    await db.commit()
    return {"status": "ended", "refund": float(refund)}


@router.get("/{tenant_id}/settlement")
async def settlement(
    tenant_id: int,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    t, _ = await _tenant_for(db, tenant_id, current)
    spent, extra, owed, refund = await _settlement(db, t)
    exps = await db.scalars(
        select(TenantExpense)
        .where(TenantExpense.tenant_id == t.id)
        .order_by(TenantExpense.id)
    )
    pays = await db.scalars(
        select(TenantExpensePayment)
        .where(TenantExpensePayment.tenant_id == t.id)
        .order_by(TenantExpensePayment.id)
    )
    return {
        "expenses": [
            {
                "id": e.id,
                "category": e.category,
                "description": e.description,
                "amount": float(e.amount),
            }
            for e in exps
        ],
        "payments": [
            {
                "id": p.id,
                "amount": float(p.amount),
                "paid_on": p.paid_on,
                "mode": p.mode,
            }
            for p in pays
        ],
        "spent": float(spent),
        "extraPaid": float(extra),
        "owed": float(owed),
        "refund": float(refund),
    }


@router.post("/{tenant_id}/tenantexpenses", status_code=201)
async def add_tenant_expense(
    tenant_id: int,
    category: str = Form(..., max_length=80),
    description: str = Form(..., max_length=500),
    amount: Decimal = Form(..., gt=0),
    file: UploadFile | None = File(None),
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    t, _ = await _tenant_for(db, tenant_id, current)
    if t.status == TenantStatus.ended:
        raise HTTPException(400, "An ended lease cannot be edited")
    rel = None
    if file:
        data = await file.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise HTTPException(413, "File is larger than 5 MB")
        ext = _sniff(data)
        if not ext:
            raise HTTPException(415, "Only PDF, JPG or PNG files are allowed")
        rel = f"tenant_{t.id}/exp_{uuid4().hex}{ext}"
        await asyncio.to_thread(
            s3.put_object, Bucket=BUCKET, Key=rel, Body=data, ContentType=MIME[ext]
        )
    db.add(
        TenantExpense(
            tenant_id=t.id,
            category=category.strip(),
            description=description.strip(),
            amount=amount,
            receipt_path=rel,
        )
    )
    await db.commit()
    return {"ok": True}


@router.post("/{tenant_id}/tenant_expense_payments", status_code=201)
async def pay_extra(
    tenant_id: int,
    body: ExtraPayIn,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    t, _ = await _tenant_for(db, tenant_id, current)
    if t.status == TenantStatus.ended:
        raise HTTPException(400, "Lease already ended")

    if body.mode.strip().lower() == "cash" and current.role.role_name not in (
        RoleType.admin,
        RoleType.super_admin,
    ):
        raise HTTPException(
            status_code=403,
            detail="Only Admin and Super Admin can record cash payments.",
        )
    _, _, owed, _ = await _settlement(db, t)
    if owed <= 0:
        raise HTTPException(400, "Nothing is owed")
    if body.amount > owed:
        raise HTTPException(400, f"Amount exceeds the ₹{owed:,.0f} owed")
    db.add(
        TenantExpensePayment(
            tenant_id=t.id,
            amount=body.amount,
            paid_on=date.today(),
            mode=body.mode,
            reference=body.reference,
        )
    )
    await db.commit()
    return {"ok": True}
