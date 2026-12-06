import asyncio
import os

from dotenv import load_dotenv

from app.core.permissions import DEFAULT_ROLE_PAGES

load_dotenv()

from sqlalchemy import select

from app.database.base import Base
from app.database.session import engine, AsyncSessionLocal
from app.models import Role, RoleType, User
from app.core.security import hash_password


async def main():
    # async with engine.begin() as conn:
    #     await conn.run_sync(Base.metadata.create_all)

    async with AsyncSessionLocal() as db:
        # roles

        for rt in RoleType:
            role = await db.scalar(select(Role).where(Role.role_name == rt))

            if not role:
                db.add(
                    Role(
                        role_name=rt,
                        pages=DEFAULT_ROLE_PAGES[rt],
                        buildings=[],
                    )
                )
                print(f"{rt.value} role created")

        await db.flush()

        sa_role = await db.scalar(
            select(Role).where(Role.role_name == RoleType.super_admin)
        )
        existing_admin = await db.scalar(
            select(User).where(User.role_id == sa_role.role_id)
        )
        if not existing_admin:
            db.add(
                User(
                    owner_id=None,
                    phone=os.environ["SUPERADMIN_PHONE"],
                    full_name=os.environ["SUPERADMIN_NAME"],
                    email=os.environ["SUPERADMIN_EMAIL"].lower(),
                    password_hash=hash_password(os.environ["SUPERADMIN_PASSWORD"]),
                    role_id=sa_role.role_id,
                    must_change_password=True,
                )
            )
            print("Super Admin created")
        else:
            print("Super Admin already exists")

        await db.commit()

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
