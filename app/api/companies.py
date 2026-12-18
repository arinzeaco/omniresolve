"""Company registration and admin user management."""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app import crud, schemas
from app.api.deps import get_current_admin
from app.core.security import create_access_token
from app.db.session import get_db
from app.models.user import User

router = APIRouter(prefix="/companies", tags=["companies"])


@router.post(
    "/register",
    status_code=status.HTTP_201_CREATED,
    response_model=schemas.CompanyRegisterResponse,
)
def register_company(body: schemas.CompanyRegister, db: Session = Depends(get_db)):
    """Create a company, its first admin, and a login token."""
    try:
        company, user = crud.register_company(db, body.name, body.email, body.password)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    return schemas.CompanyRegisterResponse(
        company_id=company.id,
        name=company.name,
        api_key=company.api_key,
        created_at=company.created_at,
        access_token=create_access_token(str(user.id)),
        role=user.role,
    )


@router.post(
    "/users",
    status_code=status.HTTP_201_CREATED,
    response_model=schemas.UserResponse,
)
def invite_staff(
    body: schemas.UserCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_admin),
):
    """Admin invites a staff user into this company."""
    try:
        return crud.invite_staff(db, current_user.company_id, body.email, body.password)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.get("/users", response_model=list[schemas.UserResponse])
def list_company_users(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_admin),
):
    """Admin list of users in this company."""
    return crud.get_company_users(db, current_user.company_id)


@router.patch("/users/{user_id}", response_model=schemas.UserResponse)
def update_company_user(
    user_id: int,
    body: schemas.UserUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_admin),
):
    """Admin updates a user in this company."""
    target = crud.get_company_user(db, user_id, current_user.company_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    if body.is_active is False and target.id == current_user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot deactivate yourself",
        )
    if body.email:
        existing = crud.get_user_by_email(db, body.email)
        if existing is not None and existing.id != target.id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email already registered",
            )
    return crud.update_user(db, target, body)
