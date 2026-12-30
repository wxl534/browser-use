"""LOC site plugin: parameters for the embedded runner and tool actions.

This is intentionally aligned with the root `sites/loc.py` contract so the embedded
`loc.loc_new` package behaves like a first-class project site plugin instead of a one-off script.
"""
from __future__ import annotations

from pydantic import BaseModel, Field

try:
    from tools_registry import register_download_site_hint
except ImportError:  # pragma: no cover - partial or isolated environment
    def register_download_site_hint(*args, **kwargs):
        return None


class NavigateLocSearchPageParams(BaseModel):
    """Jump to a LOC search page."""

    keyword: str = Field(default='china buddhist', description='Search keyword')
    page: str | int = Field(default=1, description='Page number')
    limit: str | int = Field(default=50, description='Rows per page')


class DownloadCurrentLocSearchPageImagesParams(BaseModel):
    """Batch download the currently visible LOC search page."""

    target_count: int = Field(default=100, ge=1, description='Target count of valid downloads')
    max_items: int = Field(default=50, ge=1, le=100, description='Max item count to process in this page')
    start_index: int = Field(default=0, ge=0, description='Item index to start with')
    images_per_item: int = Field(default=1, ge=1, le=5, description='Max images to save per item')
    file_prefix: str = Field(default='temple', description='Filename prefix')
    title_prefix: str = Field(default='loc', description='Title prefix')
    allowed_host_suffixes: list[str] = Field(
        default_factory=lambda: ['loc.gov', 'tile.loc.gov', 'cdn.loc.gov'],
        description='Allowed downloader host suffixes',
    )
    record_filename: str = Field(default='image_record.jsonl', description='Structured record file')
    info_filename: str = Field(default='temple_photo_info.md', description='Markdown info file')
    timeout_seconds: int = Field(default=120, ge=30, le=900, description='Timeout per item')


register_download_site_hint(
    ['loc.gov', 'tile.loc.gov', 'cdn.loc.gov'],
    item_link_selector='a[href*="/item/"]',
)
