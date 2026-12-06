from app.models.role import RoleType

PAGE_ACCESS_KEYS = [
    "owners",
    "dashboard",
    "profitability",
    "buildings",
    "units",
    "tenants",
    "rent-collection",
    "expenses",
    "electricity-water",
    "reports",
    "users-roles",
    "owner-settings",
    "monthly-closing",
]


DEFAULT_ROLE_PAGES = {
    RoleType.super_admin: PAGE_ACCESS_KEYS.copy(),
    RoleType.admin: PAGE_ACCESS_KEYS.copy(),
    RoleType.manager: [
        "buildings",
        "units",
        "tenants",
        "rent-collection",
        "expenses",
        "electricity-water",
        "monthly-closing",
    ],
    RoleType.accountant: [
        "dashboard",
        "profitability",
        "tenants",
        "rent-collection",
        "expenses",
        "electricity-water",
        "reports",
        "monthly-closing",
    ],
    RoleType.security: [],
}
