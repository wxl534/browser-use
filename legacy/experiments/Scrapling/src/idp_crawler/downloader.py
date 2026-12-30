from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from urllib.parse import urlparse

import aiohttp

from .identity import image_identity
from .models import DownloadResult
from .naming import safe_filename, unique_path
from .validation import ValidationError, validate_image_file


class ImageDownloader:
    def __init__(self, output_dir: Path, *, concurrency: int = 2, timeout: float = 30, delay: float = 0.25, max_bytes: int = 100 * 1024 * 1024):
        self.output_dir = output_dir
        self.staging = output_dir / "staging"
        self.images = output_dir / "images"
        self.staging.mkdir(parents=True, exist_ok=True)
        self.images.mkdir(parents=True, exist_ok=True)
        self.semaphore = asyncio.Semaphore(concurrency)
        self.timeout = aiohttp.ClientTimeout(total=timeout)
        self.delay = delay
        self.max_bytes = max_bytes

    async def download(self, session: aiohttp.ClientSession, url: str, *, title: str, sequence: int) -> DownloadResult:
        image_id = image_identity(url)
        part = self.staging / (hashlib.sha256(image_id.encode()).hexdigest() + ".part")
        async with self.semaphore:
            try:
                async with session.get(url, allow_redirects=False) as response:
                    if response.status in {301, 302, 303, 307, 308}:
                        location = response.headers.get("Location", "")
                        if urlparse(location).hostname != urlparse(url).hostname:
                            raise ValidationError("redirect target is outside the source host")
                    if response.status != 200:
                        raise ValidationError(f"HTTP {response.status}")
                    length = 0
                    digest = hashlib.sha256()
                    with part.open("wb") as stream:
                        async for chunk in response.content.iter_chunked(64 * 1024):
                            length += len(chunk)
                            if length > self.max_bytes:
                                raise ValidationError("response exceeds size limit")
                            digest.update(chunk)
                            stream.write(chunk)
                width, height, verified_hash = validate_image_file(part, max_bytes=self.max_bytes)
                final = unique_path(self.images, safe_filename(title, sequence, image_id))
                part.replace(final)
                if self.delay:
                    await asyncio.sleep(self.delay)
                return DownloadResult(status="committed", file_name=final.name, file_path=str(final), file_size=length, sha256=verified_hash)
            except Exception as exc:
                part.unlink(missing_ok=True)
                return DownloadResult(status="failed", error=str(exc))

    async def close(self) -> None:
        return None
