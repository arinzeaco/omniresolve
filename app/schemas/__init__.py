"""Pydantic schemas — request bodies and response models.

Routers use these classes so FastAPI can:
  - validate incoming JSON
  - document the API
  - hide internal fields on the way out
"""

from app.schemas.auth import LoginRequest, Token
from app.schemas.company import ChatRequest, CompanyRegister, CompanyRegisterResponse
from app.schemas.item import ItemCreate, ItemResponse, ItemSubmitResponse, ItemUpdate
from app.schemas.user import UserCreate, UserResponse, UserUpdate

__all__ = [
    "ChatRequest",
    "CompanyRegister",
    "CompanyRegisterResponse",
    "ItemCreate",
    "ItemResponse",
    "ItemSubmitResponse",
    "ItemUpdate",
    "LoginRequest",
    "Token",
    "UserCreate",
    "UserResponse",
    "UserUpdate",
]
