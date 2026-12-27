"""Item database operations."""

from sqlalchemy.orm import Session

from app.models.item import Item
from app.schemas.item import ItemUpdate


def get_item_for_company(db: Session, item_id: int, company_id: int) -> Item | None:
    """One ticket owned by this company, or None."""
    return (
        db.query(Item)
        .filter(Item.id == item_id, Item.company_id == company_id)
        .first()
    )


def get_item_for_user(db: Session, item_id: int, user_id: int) -> Item | None:
    """One ticket owned by this person, or None."""
    return (
        db.query(Item)
        .filter(Item.id == item_id, Item.user_id == user_id)
        .first()
    )


def get_items_for_company(
    db: Session,
    company_id: int,
    skip: int = 0,
    limit: int = 10,
) -> list[Item]:
    """This company's tickets, newest first."""
    return (
        db.query(Item)
        .filter(Item.company_id == company_id)
        .order_by(Item.id.desc())
        .offset(skip)
        .limit(limit)
        .all()
    )


def get_items_for_user(
    db: Session,
    user_id: int,
    skip: int = 0,
    limit: int = 10,
) -> list[Item]:
    """This person's tickets, newest first."""
    return (
        db.query(Item)
        .filter(Item.user_id == user_id)
        .order_by(Item.id.desc())
        .offset(skip)
        .limit(limit)
        .all()
    )


def create_item(db: Session, **fields) -> Item:
    """Insert a row from keyword fields and commit."""
    db_item = Item(**fields)
    db.add(db_item)
    db.commit()
    db.refresh(db_item)
    return db_item


def update_item(db: Session, db_item: Item, item: ItemUpdate) -> Item:
    """Apply the fields the caller set. Unset fields are left alone."""
    data = item.model_dump(exclude_unset=True)
    for field, value in data.items():
        setattr(db_item, field, value)
    db.commit()
    db.refresh(db_item)
    return db_item


def delete_item(db: Session, db_item: Item) -> None:
    """Delete the row and commit. Does not remove a Qdrant point."""
    db.delete(db_item)
    db.commit()
