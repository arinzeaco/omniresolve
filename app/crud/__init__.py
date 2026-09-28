"""CRUD helpers — the only place routers should talk to the database.

Keep SQL here so routers stay thin (validate → call crud → return).
"""

from app.crud.item import create_item, delete_item, get_item, get_items, update_item
from app.crud.users import (
    authenticate_user,
    create_user,
    delete_user,
    get_user,
    get_user_by_email,
    get_users,
    update_user,
)

__all__ = [
    "authenticate_user",
    "create_item",
    "create_user",
    "delete_item",
    "delete_user",
    "get_item",
    "get_items",
    "get_user",
    "get_user_by_email",
    "get_users",
    "update_item",
    "update_user",
]
