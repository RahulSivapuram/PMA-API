import asyncio
from datetime import date
from decimal import Decimal
import os
from typing import Any
import re
from uuid import uuid4
from fastapi import APIRouter, Depends, File, HTTPException, Path, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from pathlib import Path as FilePath
from app.api.deps import require_roles
from app.api.routes.units_router import building_for
from app.database.session import get_db
from app.models.building import Building
from app.models.rent import RentDue, RentPayment
from app.models.role import RoleType
from app.models.tenants import Tenant, TenantStatus
from app.models.unit import Unit, UnitStatus
from app.models.user import User
from app.schemas.tenant_schema import _CLEARABLE, DocumentsIn, TenantUpdate
from dotenv import load_dotenv

load_dotenv()


router = APIRouter(prefix="/tenants", tags=["tenants"])
ROLES = (RoleType.super_admin, RoleType.admin, RoleType.manager)


UPLOAD_DIR = FilePath(os.getenv("UPLOAD_DIR", "uploads")).resolve()
MAX_BYTES = 5 * 1024 * 1024
KEY_RE = re.compile(r"[a-z0-9_-]{1,40}")
MIME = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".png": "image/png"}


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
    annual_hike_pct: Decimal = Field(default=0, ge=0, le=100)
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
        "annual_hike_pct": float(t.annual_hike_pct),
        "security_deposit": float(t.security_deposit),
        "deposit_received": float(t.deposit_received),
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
    await db.commit()
    return {"status": "active"}


@router.post("/{tenant_id}/end_lease")
async def end_lease(
    tenant_id: int,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    t, unit = await _tenant_for(db, tenant_id, current)
    if t.status == TenantStatus.ended:
        raise HTTPException(400, "Lease already ended")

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
        raise HTTPException(
            400,
            f"₹{dues - paid:,.0f} is still pending (rent or other charges). Clear all dues before ending the lease.",
        )

    if t.status == TenantStatus.active and unit and unit.tenant_id == t.id:
        unit.status = UnitStatus.vacant
        unit.tenant_id = None
    t.status = TenantStatus.ended
    t.ended_on = date.today()
    await db.commit()
    return {"status": "ended"}


async def _detail(db: AsyncSession, t: Tenant, unit: Unit) -> dict:
    b = await db.get(Building, t.building_id)
    return _out(t, unit.number if False else unit.unit_number, b.name)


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
    await db.commit()
    await db.refresh(t)
    return await _detail(db, t, unit)


# documents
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

    data = await file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "File is larger than 5 MB")
    ext = _sniff(data)
    if not ext:
        raise HTTPException(415, "Only PDF, JPG or PNG files are allowed")

    rel = f"tenant_{t.id}/{uuid4().hex}{ext}"
    target = UPLOAD_DIR / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    await asyncio.to_thread(target.write_bytes, data)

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
        target.unlink(missing_ok=True)
        raise
    if old_path:
        (UPLOAD_DIR / old_path).unlink(missing_ok=True)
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
    p = (UPLOAD_DIR / d["path"]).resolve() if d else None
    if not p or UPLOAD_DIR not in p.parents or not p.is_file():
        raise HTTPException(404, "File not found")
    return FileResponse(p, filename=d.get("fileName"), media_type=MIME.get(p.suffix))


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
    (UPLOAD_DIR / old_path).unlink(missing_ok=True)
    return {"documents": _public_docs(t)}
