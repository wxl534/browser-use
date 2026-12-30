"""Huntington Archive action parameters."""
from pydantic import BaseModel, Field

from adapters.huntington import HuntingtonAdapter, object_id
from tools_registry import register_download_site_hint


class NavigateHuntingtonSearchPageParams(BaseModel):
    keyword: str = Field(min_length=1)
    page: int = Field(default=1, ge=1)
    limit: int = Field(default=25, description='数据库固定每页 25 条')


class DownloadCurrentHuntingtonSearchPageImagesParams(BaseModel):
    target_count: int = Field(default=10, ge=1)
    max_items: int = Field(default=25, ge=1, le=100)
    start_index: int = Field(default=0, ge=0)
    images_per_item: int = Field(default=0, ge=0)
    file_prefix: str = 'huntington'
    title_prefix: str = 'huntington'
    allowed_host_suffixes: list[str] = Field(default_factory=HuntingtonAdapter().default_host_suffixes)
    record_filename: str = 'image_record.jsonl'
    info_filename: str = 'temple_photo_info.md'
    timeout_seconds: int = Field(default=120, ge=30, le=900)


register_download_site_hint(
    ['dsal.uchicago.edu'], item_id_from_urls=object_id,
    item_link_selector='#results_container a[href*="show_detail.py?ObjectID="]',
)
