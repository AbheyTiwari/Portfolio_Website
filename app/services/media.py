import hashlib
import io
import warnings
from uuid import uuid4

from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.models.content import MediaAsset

MAX_UPLOAD_BYTES = 8 * 1024 * 1024
MAX_TOTAL_BYTES = 200 * 1024 * 1024
Image.MAX_IMAGE_PIXELS = 40_000_000


def _encode_webp(image: Image.Image, width: int) -> tuple[bytes, int, int]:
    ratio = min(1, width / image.width)
    size = (max(1, round(image.width * ratio)), max(1, round(image.height * ratio)))
    if size != image.size:
        image = image.resize(size, Image.Resampling.LANCZOS)
    output = io.BytesIO()
    image.save(output, "WEBP", quality=82, method=6)
    return output.getvalue(), image.width, image.height


def _to_rgb(image: Image.Image) -> Image.Image:
    if image.mode in ("RGBA", "LA"):
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, "white")
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    return image.convert("RGB")


def store_image(db: Session, data: bytes, alt_text: str, *, og_image: bool = False) -> str:
    if not alt_text.strip() or len(alt_text.strip()) > 240:
        raise ValueError("Alt text is required and must be at most 240 characters")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("Image exceeds the 8 MB upload limit")
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        try:
            source = Image.open(io.BytesIO(data))
            if source.format not in {"PNG", "JPEG", "WEBP"}:
                raise ValueError("Only PNG, JPEG, and WebP images are accepted")
            source.verify()
            source = Image.open(io.BytesIO(data))
            if source.width * source.height > 40_000_000:
                raise ValueError("Image exceeds the 40 megapixel limit")
            image = ImageOps.exif_transpose(source)
            image.load()
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
            raise ValueError("The image is invalid or exceeds the pixel limit") from exc
    image = _to_rgb(image)
    if og_image and (image.width < 1200 or image.height < 630):
        raise ValueError("An OG image must be at least 1200 by 630 pixels")
    group_id = uuid4()
    variants = []
    if og_image:
        og = ImageOps.fit(image, (1200, 630), method=Image.Resampling.LANCZOS)
        output = io.BytesIO()
        og.save(output, "WEBP", quality=82, method=6)
        variants.append((output.getvalue(), 1200, 630))
    else:
        for width in (480, 800, 1200):
            if width <= image.width:
                variants.append(_encode_webp(image.copy(), width))
    if not variants:
        variants.append(_encode_webp(image.copy(), image.width))
    if db.bind and db.bind.dialect.name == "postgresql":
        db.execute(text("LOCK TABLE media_assets IN EXCLUSIVE MODE"))
    total = db.scalar(select(func.coalesce(func.sum(func.length(MediaAsset.data)), 0))) or 0
    if total + sum(len(variant[0]) for variant in variants) > MAX_TOTAL_BYTES:
        raise ValueError("Media storage is full (200 MB maximum)")
    for encoded, width, height in variants:
        digest = hashlib.sha256(encoded).hexdigest()
        db.add(MediaAsset(
            group_id=group_id, width=width, height=height, mime="image/webp",
            sha256=digest, data=encoded,
        ))
    db.flush()
    return str(group_id)
