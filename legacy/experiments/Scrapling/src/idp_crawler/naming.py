from __future__ import annotations

import hashlib
import re
from pathlib import Path


def safe_filename(title: str, sequence: int, image_id: str, suffix: str = ".jpg", max_length: int = 180) -> str:
    cleaned = re.sub(r"[<>:\"/\\|?*\x00-\x1f]", "_", " ".join((title or "untitled").split())).strip(" .") or "untitled"
    if cleaned.upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
        cleaned = "_" + cleaned
    suffix = suffix if suffix.startswith(".") else "." + suffix
    digest = hashlib.sha256(image_id.encode()).hexdigest()[:12]
    stem = f"{sequence:06d}_{cleaned}_{digest}"
    return stem[: max(1, max_length - len(suffix))] + suffix


def unique_path(directory: Path, name: str) -> Path:
    candidate = directory / name
    if not candidate.exists():
        return candidate
    stem, suffix = candidate.stem, candidate.suffix
    for index in range(2, 10000):
        candidate = directory / f"{stem}_{index}{suffix}"
        if not candidate.exists():
            return candidate
    raise RuntimeError("unable to allocate a unique output filename")
