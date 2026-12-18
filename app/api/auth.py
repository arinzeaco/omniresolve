"""Staff login. New companies register at POST /companies/register."""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app import crud, schemas
from app.api.deps import get_current_user
from app.core.security import create_access_token
from app.db.session import get_db
from app.models.user import User

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=schemas.Token)
def login(payload: schemas.LoginRequest, db: Session = Depends(get_db)):
    """Issue a Bearer token. Unknown or inactive staff get 401."""
    user = crud.authenticate_user(db, payload.email, payload.password)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    company = crud.get_company(db, user.company_id) if user.company_id else None
    return schemas.Token(
        access_token=create_access_token(str(user.id)),
        company_id=user.company_id,
        api_key=company.api_key if company else None,
        role=user.role,
    )


@router.get("/me", response_model=schemas.UserResponse)
def read_me(current_user: User = Depends(get_current_user)):
    """Return the staff user for the current Bearer token."""
    return current_user
