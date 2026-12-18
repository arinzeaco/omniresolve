"""CRUD helpers — the only place routers should talk to the database.

Keep SQL here so routers stay thin (validate → call crud → return).
"""

from app.crud.companies import (
    create_company,
    get_company,
    get_company_by_api_key,
    get_company_by_name,
    register_company,
)
from app.crud.item import (
    create_item,
    delete_item,
    get_item_for_company,
    get_item_for_user,
    get_items_for_company,
    get_items_for_user,
    update_item,
)
from app.crud.users import (
    authenticate_user,
    create_user,
    delete_user,
    get_company_user,
    get_company_users,
    get_user,
    get_user_by_email,
    get_users,
    invite_staff,
    update_user,
)

__all__ = [
    "authenticate_user",
    "create_company",
    "create_item",
    "create_user",
    "delete_item",
    "delete_user",
    "get_company",
    "get_company_by_api_key",
    "get_company_by_name",
    "get_company_user",
    "get_company_users",
    "get_item_for_company",
    "get_item_for_user",
    "get_items_for_company",
    "get_items_for_user",
    "get_user",
    "get_user_by_email",
    "get_users",
    "invite_staff",
    "register_company",
    "update_item",
    "update_user",
]
