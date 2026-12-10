from datetime import date, datetime, timezone
from decimal import Decimal
from collections import defaultdict
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_roles
from app.api.routes.units_router import building_for
from app.database.session import get_db
from app.models.building import Building
from app.models.rent import RentDue, RentPayment
from app.models.role import RoleType
from app.models.tenants import Tenant, TenantStatus
from app.models.unit import Unit
from app.models.user import User
from app.schemas.rent_schema import PaymentIn, RaiseIn, pay_out, scope, status_of

router = APIRouter(prefix="/rentCollection", tags=["rentCollection"])
ROLES = (RoleType.super_admin, RoleType.admin, RoleType.manager, RoleType.accountant)


@router.get("/get_dues")
async def get_dues(
    building_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    stmt = scope(
        select(RentDue, Tenant.name, Tenant.mobile, Unit.unit_number, Building.name)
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
    for d, tn, mob, un, bn in rows:
        p = paid.get(d.id) or Decimal(0)
        out.append(
            {
                "id": d.id,
                "tenant_id": d.tenant_id,
                "building_id": d.building_id,
                "month": d.month,
                "kind": d.kind,
                "due_date": d.due_date,
                "amount": float(d.amount),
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


@router.post("/raise")
async def raise_rent(
    body: RaiseIn,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(
        require_roles(RoleType.super_admin, RoleType.admin, RoleType.manager)
    ),
):
    stmt = scope(
        select(Tenant)
        .join(Building, Building.id == Tenant.building_id)
        .where(Tenant.status == TenantStatus.active),
        current,
        body.building_id,
    )
    tenants = (await db.scalars(stmt)).all()
    have = set(
        await db.scalars(
            select(RentDue.tenant_id).where(
                RentDue.month == body.month,
                RentDue.kind == "Rent",
                RentDue.tenant_id.in_([t.id for t in tenants] or [0]),
            )
        )
    )
    y, m = map(int, body.month.split("-"))
    new = [
        RentDue(
            building_id=t.building_id,
            unit_id=t.unit_id,
            tenant_id=t.id,
            month=body.month,
            kind="Rent",
            amount=t.monthly_rent + t.maintenance_charge + t.parking_charge,
            due_date=date(y, m, min(t.rent_due_day, 28)),
        )
        for t in tenants
        if t.id not in have
    ]
    db.add_all(new)
    await db.commit()
    return {"created": len(new)}


async def _due_for(db, due_id, current):
    d = await db.get(RentDue, due_id)
    if not d:
        raise HTTPException(404, "Due not found")
    await building_for(db, d.building_id, current)
    return d


@router.post("/dues/{due_id}/payments", status_code=201)
async def record_payment(
    due_id: int,
    body: PaymentIn,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_roles(*ROLES)),
):
    d = await _due_for(db, due_id, current)
    paid = await db.scalar(
        select(func.coalesce(func.sum(RentPayment.amount), 0)).where(
            RentPayment.due_id == d.id
        )
    )
    if body.amount > d.amount - paid:
        raise HTTPException(400, f"More than the balance of {d.amount - paid}")
    p = RentPayment(due_id=d.id, building_id=d.building_id, **body.model_dump())
    db.add(p)
    await db.flush()
    p.receipt_no = f"RCP-{p.id:05d}"
    await db.commit()
    return {"id": p.id, "receipt_no": p.receipt_no}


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
