from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class CrawlerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    keyword: str
    target_count: int = Field(gt=0)
    images_per_item: int = Field(default=1, ge=1, le=20)
    page_size: Literal[50] = 50
    sort: str = "relevance"
    output: str = "data/runs/idp"
    proxy: str | None = None
    headless: bool = True
    timeout_seconds: float = Field(default=30, gt=0)
    retry_budget: int = Field(default=3, ge=0, le=20)
    http_concurrency: int = Field(default=2, ge=1, le=32)
    delay_seconds: float = Field(default=0.25, ge=0)
    cf_enabled: bool = True
    cf_url: str = "https://idp.bl.uk/collection/?term=temple&limit=50"
    cf_storage_state: str | None = None
    cf_refresh_margin_seconds: int = Field(default=180, ge=0)
    cf_refresh_retries: int = Field(default=1, ge=0, le=3)

    @field_validator("keyword")
    @classmethod
    def normalize_keyword(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise ValueError("keyword must not be empty")
        return value

    def fingerprint(self, adapter_version: str = "idp-v1") -> str:
        import hashlib, json
        payload = {"site": "idp", "adapter_version": adapter_version,
                   "keyword": self.keyword,
                   "page_size": self.page_size, "sort": self.sort,
                   "images_per_item": self.images_per_item}
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


class ResolvedImage(BaseModel):
    image_id: str
    url: str
    canvas_id: str | None = None
    image_index: int = 0
    width: int | None = None
    height: int | None = None
    provenance: str = "manifest"


class ItemMetadata(BaseModel):
    item_id: str
    detail_url: str
    title: str = ""
    collection_title: str = ""
    metadata: dict[str, str] = Field(default_factory=dict)
    summary: str = ""


class SearchItem(BaseModel):
    item_id: str
    detail_url: str
    title: str = ""
    source_index: int = 0
    manifest_url: str | None = None


class DownloadResult(BaseModel):
    status: Literal["committed", "duplicate", "failed"]
    file_name: str | None = None
    file_path: str | None = None
    file_size: int = 0
    sha256: str | None = None
    error: str | None = None
    recorded_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class RunSummary(BaseModel):
    run_id: str
    status: str
    unique_successes: int
    target_count: int
    failures: int
    remaining: int
    details: dict[str, Any] = Field(default_factory=dict)
