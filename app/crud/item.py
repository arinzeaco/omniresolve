"""Item database operations."""

from sqlalchemy.orm import Session

from app.models.item import Item
from app.schemas.item import ItemUpdate


def get_item(db: Session, item_id: int) -> Item | None:
    """Return one item, or None when the id is missing."""
    return db.query(Item).filter(Item.id == item_id).first()


def get_items(db: Session, skip: int = 0, limit: int = 10) -> list[Item]:
    """Page of items, newest first."""
    return (
        db.query(Item)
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
