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
from app.crud.documents import (
    create_document,
    get_document_for_owner,
    list_documents,
    list_widget_documents,
    next_version,
    publish_document,
    unpublish_document,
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
    register_personal,
    update_user,
)
from app.crud.widget_keys import (
    get_widget_key_for_owner,
    owner_for_widget_key,
    regenerate_widget_key,
)

__all__ = [
    "authenticate_user",
    "create_company",
    "create_document",
    "create_item",
    "create_user",
    "delete_item",
    "delete_user",
    "get_company",
    "get_company_by_api_key",
    "get_company_by_name",
    "get_document_for_owner",
    "get_company_user",
    "get_company_users",
    "get_item_for_company",
    "get_item_for_user",
    "get_items_for_company",
    "get_items_for_user",
    "get_user",
    "get_user_by_email",
    "get_widget_key_for_owner",
    "get_users",
    "invite_staff",
    "list_documents",
    "list_widget_documents",
    "next_version",
    "owner_for_widget_key",
    "publish_document",
    "regenerate_widget_key",
    "register_company",
    "register_personal",
    "unpublish_document",
    "update_item",
    "update_user",
]
