"""Catalogue PDFs and offer photos.

* Catalogues are PDFs the owner uploads, kept as a small library; one is the "current" catalogue, which
  reorder invites send. A promotion sends any catalogue in the library as a PDF in the message.
* Offer photos (for "a photo with an offer" promotions) are shrunk to JPEGs (max 1000 px) so the free
  database stays small.
"""

import io

from PIL import Image, UnidentifiedImageError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import settings, storage
from app.limits import MAX_PIXELS
from app.models import Campaign, StoredFile

CATALOGUE = "catalogue"
PRODUCT_PHOTO = "product_photo"  # photos from the old Products page: still viewable in old promotions
OFFER_IMAGE = "offer_image"
PHOTO_MAX_PX = 1000


# ---------- photos ----------

def save_photo(db: Session, filename: str, data: bytes, kind: str = OFFER_IMAGE) -> StoredFile:
    """Store a photo as a JPEG no larger than PHOTO_MAX_PX (WhatsApp accepts JPEG/PNG images up to 5 MB)."""
    try:
        img = Image.open(io.BytesIO(data), formats=["JPEG", "PNG", "WEBP"])
        width, height = img.size  # read from the header: nothing big is decoded yet
        if width * height > MAX_PIXELS:
            raise storage.StorageError(f"{filename} is too big ({width}×{height}). Use a photo under 40 megapixels.")
        img.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise storage.StorageError(f"{filename} is not a photo (use JPG, PNG or WebP)") from None
    img = img.convert("RGB")
    img.thumbnail((PHOTO_MAX_PX, PHOTO_MAX_PX))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=85, optimize=True)
    stem = filename.rsplit(".", 1)[0] or "photo"
    return storage.save(db, kind, f"{stem}.jpg", "image/jpeg", out.getvalue())


# ---------- the catalogue library ----------

def catalogues(db: Session) -> list[StoredFile]:
    return list(db.scalars(select(StoredFile).where(StoredFile.kind == CATALOGUE).order_by(StoredFile.id.desc())).all())


def current_catalogue(db: Session) -> StoredFile | None:
    file_id = settings.get(db, "current_catalogue_file_id")
    f = storage.load(db, int(file_id)) if file_id.isdigit() else None
    return f if f is not None and f.kind == CATALOGUE else None


def add_catalogue(db: Session, filename: str, data: bytes, make_current: bool = True) -> StoredFile:
    if not filename.lower().endswith(".pdf") or not data.startswith(b"%PDF"):
        raise storage.StorageError("The catalogue must be a PDF file")
    f = storage.save(db, CATALOGUE, filename, "application/pdf", data)
    db.commit()
    if make_current:
        settings.set_value(db, "current_catalogue_file_id", f.id)
    return f


def set_current(db: Session, file_id: int) -> None:
    f = storage.load(db, file_id)
    if f is None or f.kind != CATALOGUE:
        raise storage.StorageError("That catalogue no longer exists")
    settings.set_value(db, "current_catalogue_file_id", f.id)


def delete_catalogue(db: Session, file_id: int) -> None:
    f = storage.load(db, file_id)
    if f is None or f.kind != CATALOGUE:
        return
    if db.scalar(select(Campaign.id).where(Campaign.catalogue_file_id == f.id).limit(1)):
        raise storage.StorageError("A promotion uses this catalogue, so it is kept")
    if settings.get(db, "current_catalogue_file_id") == str(f.id):
        settings.set_value(db, "current_catalogue_file_id", "")
    db.delete(f)
    db.commit()
