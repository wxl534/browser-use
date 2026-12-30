from __future__ import annotations

import hashlib
from pathlib import Path

from PIL import Image


class ValidationError(ValueError):
    pass


def validate_image_file(path: Path, *, max_bytes: int = 100 * 1024 * 1024, min_width: int = 64, min_height: int = 64) -> tuple[int, int, str]:
    if not path.exists() or path.stat().st_size == 0:
        raise ValidationError("empty or missing file")
    if path.stat().st_size > max_bytes:
        raise ValidationError("file exceeds size limit")
    with path.open("rb") as stream:
        prefix = stream.read(512).lower()
    if b"<html" in prefix or b"<!doctype" in prefix:
        raise ValidationError("HTML response is not an image")
    try:
        with Image.open(path) as image:
            image.verify()
        with Image.open(path) as image:
            width, height = image.size
    except Exception as exc:
        raise ValidationError(f"invalid image: {exc}") from exc
    if width < min_width or height < min_height:
        raise ValidationError("image is below minimum dimensions")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return width, height, digest
