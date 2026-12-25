"""Pydantic schemas — request bodies and response models.

Routers use these classes so FastAPI can:
  - validate incoming JSON
  - document the API
  - hide internal fields on the way out
"""

from app.schemas.auth import LoginRequest, RegisterRequest, Token
from app.schemas.company import ChatRequest, CompanyRegister, CompanyRegisterResponse
from app.schemas.document import (
    DocumentResponse,
    WidgetChatRequest,
    WidgetChatResponse,
    WidgetKeyCreated,
    WidgetKeyStatus,
)
from app.schemas.item import ItemCreate, ItemResponse, ItemSubmitResponse, ItemUpdate
from app.schemas.user import UserCreate, UserResponse, UserUpdate

__all__ = [
    "ChatRequest",
    "CompanyRegister",
    "CompanyRegisterResponse",
    "DocumentResponse",
    "ItemCreate",
    "ItemResponse",
    "ItemSubmitResponse",
    "ItemUpdate",
    "LoginRequest",
    "RegisterRequest",
    "Token",
    "UserCreate",
    "UserResponse",
    "UserUpdate",
    "WidgetChatRequest",
    "WidgetChatResponse",
    "WidgetKeyCreated",
    "WidgetKeyStatus",
]
