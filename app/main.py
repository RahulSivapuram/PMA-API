from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import os
from dotenv import load_dotenv
import app.models
from app.api.routes import (
    auth,
    buildings_routes,
    closing_router,
    expenses_router,
    reservations_router,
    setup_router,
    owners_routes,
    profitability_router,
    rent_router,
    reports_router,
    tenants_router,
    units_router,
    users_roles_routes,
    utilities_router,
)

load_dotenv()

app = FastAPI(title=os.getenv("APP_NAME"), version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        os.getenv("FRONTEND_URL"),
    ],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)


app.include_router(auth.router, prefix="/api/v1")
app.include_router(owners_routes.router, prefix="/api/v1")
app.include_router(buildings_routes.router, prefix="/api/v1")
app.include_router(users_roles_routes.router, prefix="/api/v1")
app.include_router(units_router.router, prefix="/api/v1")
app.include_router(tenants_router.router, prefix="/api/v1")
app.include_router(rent_router.router, prefix="/api/v1")
app.include_router(expenses_router.router, prefix="/api/v1")
app.include_router(reports_router.router, prefix="/api/v1")
app.include_router(utilities_router.router, prefix="/api/v1")
app.include_router(profitability_router.router, prefix="/api/v1")
app.include_router(closing_router.router, prefix="/api/v1")
app.include_router(setup_router.router, prefix="/api/v1")
app.include_router(reservations_router.router, prefix="/api/v1")


@app.get("/health")
async def health():
    return {"status": "healthy", "application": os.getenv("APP_NAME")}
