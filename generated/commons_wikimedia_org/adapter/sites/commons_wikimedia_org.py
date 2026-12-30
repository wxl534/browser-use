"""Generated Pydantic site plugin for Wikimedia Commons."""
from pydantic import BaseModel, Field

from tools_registry import register_download_site_hint


class NavigateCommonsWikimediaOrgSearchPageParams(BaseModel):
    keyword: str = Field(default="search", description="Search keyword")
    page: str | int = Field(default=1, description="Search result page")
    limit: str | int = Field(default=50, description="Items per page")


class DownloadCurrentCommonsWikimediaOrgSearchPageImagesParams(BaseModel):
    target_count: int = Field(default=100, ge=1)
    max_items: int = Field(default=50, ge=1, le=100)
    start_index: int = Field(default=0, ge=0)
    images_per_item: int = Field(default=1, ge=1, le=5)
    file_prefix: str = Field(default="commons_wikimedia_org")
    title_prefix: str = Field(default="commons_wikimedia_org")
    allowed_host_suffixes: list[str] = Field(default_factory=lambda: [
  "upload.wikimedia.org",
  "thumb.wikimedia.org"
])
    record_filename: str = Field(default="image_record.jsonl")
    info_filename: str = Field(default="photo_info.md")
    timeout_seconds: int = Field(default=120, ge=30, le=900)


register_download_site_hint(
    [
  "upload.wikimedia.org",
  "thumb.wikimedia.org"
],
    item_link_selector="a[title^='File:']",
)
