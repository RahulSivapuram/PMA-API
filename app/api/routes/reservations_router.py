import asyncio
from datetime import date, timedelta
from decimal import Decimal
import re
from sqlite3 import IntegrityError
from uuid import uuid4
import boto3
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from botocore.config import Config

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field

from app.api.deps import require_roles

from app.database.base import Base, TimestampMixin
from app.database.session import get_db
from app.models.building import Building
from app.models.reservation import Reservation
from app.models.role import RoleType
from app.models.tenants import Tenant
from app.models.unit import Unit, UnitStatus
from app.models.user import User
import os

router = APIRouter(prefix="/reservations", tags=["reservations"])
ROLES = (RoleType.super_admin, RoleType.admin, RoleType.manager)
MIN_BOOKING = Decimal("2000")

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


def _sniff(data: bytes) -> str | None:
    """Detect the type from the file's first bytes, not the client's claim."""
    if data.startswith(b"%PDF"):
        return ".pdf"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    return None


async def building_for(db: AsyncSession, building_id: int, current: User) -> Building:
    b = await db.get(Building, building_id)
    if not b or (current.owner_id is not None and b.owner_id != current.owner_id):
        raise HTTPException(404, "Building not found")
    if current.role.role_name == RoleType.manager and b.manager_id != current.id:
        raise HTTPException(403, "Not your building")
    return b


class ReservationIn(BaseModel):
    unitId: int
    name: str = Field(min_length=1, max_length=150)
    mobile: str = Field(pattern=r"^\d{10}$")
    amount: Decimal = Field(ge=MIN_BOOKING)
    mode: str
    validUntil: date


def _out(r: Reservation):
    return {
        "id": r.id,
        "receiptNo": f"BK-{r.id:05d}",
        "unitId": r.unit_id,
        "name": r.name,
        "mobile": r.mobile,
        "amount": float(r.amount),
        "mode": r.mode,
        "paidOn": r.paid_on,
        "validUntil": r.valid_until,
        "status": r.status,
        "hasProof": bool(r.proof_path),
    }


async def _mine(db, reservation_id, current):
    r = await db.get(Reservation, reservation_id)
    if not r:
        raise HTTPException(404, "Booking not found")
    await building_for(db, r.building_id, current)
    return r


@router.get("/unit/{unit_id}")
async def list_for_unit(
    unit_id: int,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    unit = await db.get(Unit, unit_id)
    if not unit:
        raise HTTPException(404, "Unit not found")
    await building_for(db, unit.building_id, current)
    rows = await db.scalars(
        select(Reservation)
        .where(Reservation.unit_id == unit_id)
        .order_by(Reservation.id.desc())
    )
    return [_out(r) for r in rows]


@router.post("", status_code=201)
async def reserve(
    body: ReservationIn,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    unit = await db.get(Unit, body.unitId)
    if not unit:
        raise HTTPException(404, "Unit not found")
    await building_for(db, unit.building_id, current)
    if body.mode.strip().lower() == "cash" and current.role.role_name not in (
        RoleType.admin,
        RoleType.super_admin,
    ):
        raise HTTPException(
            status_code=403,
            detail="Only Admin and Super Admin can reserve using Cash.",
        )
    if unit.status != UnitStatus.vacant:
        raise HTTPException(409, "Only a vacant unit can be reserved.")
    if body.validUntil < date.today():
        raise HTTPException(422, "Valid-until date is in the past.")
    r = Reservation(
        building_id=unit.building_id,
        unit_id=unit.id,
        name=body.name,
        mobile=body.mobile,
        amount=body.amount,
        mode=body.mode,
        paid_on=date.today(),
        valid_until=body.validUntil,
    )
    db.add(r)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "This unit is already reserved.")
    await db.refresh(r)
    return _out(r)


@router.post("/{reservation_id}/cancel")
async def cancel(
    reservation_id: int,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    r = await db.get(Reservation, reservation_id)

    if not r or r.status != "active":
        raise HTTPException(404, "Active booking not found")

    await building_for(db, r.building_id, current)

    r.status = "forfeited"
    r.forfeited_on = date.today()

    await db.commit()
    await db.refresh(r)

    return _out(r)


async def apply_reservation(db: AsyncSession, t: Tenant):
    r = await db.scalar(
        select(Reservation).where(
            Reservation.unit_id == t.unit_id, Reservation.status == "active"
        )
    )
    if not r:
        return
    if r.mobile != t.mobile:
        raise HTTPException(409, "This unit is reserved by another person.")
    t.deposit_received += r.amount  # booking amount counts towards the deposit
    r.status = "converted"


@router.get("/active")
async def active_units(
    db: AsyncSession = Depends(get_db), current: User = Depends(require_roles(*ROLES))
):
    q = (
        select(Reservation.unit_id)
        .join(Building, Building.id == Reservation.building_id)
        .where(Reservation.status == "active")
    )
    if current.owner_id is not None:
        q = q.where(Building.owner_id == current.owner_id)
    if current.role.role_name == RoleType.manager:
        q = q.where(Building.manager_id == current.id)
    return (await db.scalars(q)).all()


@router.get("/{reservation_id}/proof")
async def proof_url(
    reservation_id: int,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    r = await _mine(db, reservation_id, current)
    if not r.proof_path:
        raise HTTPException(404, "No receipt uploaded")
    return {
        "url": s3.generate_presigned_url(
            "get_object", Params={"Bucket": BUCKET, "Key": r.proof_path}, ExpiresIn=300
        )
    }


@router.get("/forfeited")
async def forfeited_total(
    month: str,
    building_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    start = date.fromisoformat(f"{month}-01")
    end = (start + timedelta(days=32)).replace(day=1)
    q = (
        select(func.coalesce(func.sum(Reservation.amount), 0))
        .join(Building, Building.id == Reservation.building_id)
        .where(
            Reservation.status == "forfeited",
            Reservation.forfeited_on >= start,
            Reservation.forfeited_on < end,
        )
    )
    if building_id:
        q = q.where(Building.id == building_id)
    if current.owner_id is not None:
        q = q.where(Building.owner_id == current.owner_id)
    if current.role.role_name == RoleType.manager:
        q = q.where(Building.manager_id == current.id)
    return {"amount": float(await db.scalar(q))}


@router.post("/{reservation_id}/proof")
async def upload_proof(
    reservation_id: int,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    r = await _mine(db, reservation_id, current)
    data = await file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "File is larger than 5 MB")
    ext = _sniff(data)
    if not ext:
        raise HTTPException(415, "Only PDF, JPG or PNG files are allowed")
    rel = f"reservation_{r.id}/{uuid4().hex}{ext}"
    await asyncio.to_thread(
        s3.put_object, Bucket=BUCKET, Key=rel, Body=data, ContentType=MIME[ext]
    )
    old = r.proof_path
    r.proof_path, r.proof_name = rel, (file.filename or "receipt")[:150]
    try:
        await db.commit()
    except Exception:
        await _delete(rel)
        raise
    if old:
        await _delete(old)
    return {"ok": True}
