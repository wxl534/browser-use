"""Typed models for site adapter configuration, evidence, and validation.

These models encode the contracts that the codegen pipeline, validator, and
runtime must agree on.  They use Pydantic v2 with strict validation.
"""
from __future__ import annotations

import re
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator


# ---------------------------------------------------------------------------
# Search configuration
# ---------------------------------------------------------------------------

class SearchConfig(BaseModel):
    """How to construct a search request for this site."""
    model_config = ConfigDict(extra='forbid', validate_by_name=True, validate_by_alias=True)

    url: str = Field(min_length=1, description="The search results page URL (source2_url from discovery)")
    keyword_param: str = Field(min_length=1, description="Query parameter name for the search keyword")
    page_param: str = Field(min_length=1, description="Query parameter name for pagination page number")
    limit_param: str | None = None  # optional — not all sites support per-page limits
    fixed_query_params: dict[str, str] = Field(default_factory=dict)

    @field_validator('url')
    @classmethod
    def _url_must_be_http(cls, v: str) -> str:
        from urllib.parse import urlparse
        parsed = urlparse(v)
        if parsed.scheme not in ('http', 'https'):
            raise ValueError(f"search.url must be http/https, got {v!r}")
        if not parsed.hostname:
            raise ValueError(f"search.url has no hostname: {v!r}")
        return v

    @field_validator('keyword_param', 'page_param', mode='after')
    @classmethod
    def _no_todo(cls, v: str, info) -> str:
        if v.startswith('TODO'):
            raise ValueError(f"{info.field_name} must not be a TODO placeholder ({v!r})")
        return v


# ---------------------------------------------------------------------------
# Pagination
# ---------------------------------------------------------------------------

class PaginationConfig(BaseModel):
    """Pagination mode and parameters."""
    model_config = ConfigDict(extra='forbid')

    mode: str = Field(pattern=r'^(page|offset|none)$', description="Pagination mode")
    param: str | None = None
    first_value: int = 1
    limit_param: str | None = None


# ---------------------------------------------------------------------------
# Item extraction selectors
# ---------------------------------------------------------------------------

class ItemSelectors(BaseModel):
    """CSS selectors for extracting items from search results pages."""
    model_config = ConfigDict(extra='forbid')

    container_selector: str = Field(min_length=1)
    link_selector: str = "a[href]"
    title_selector: str = Field(min_length=1)

    @field_validator('container_selector', 'link_selector', 'title_selector', mode='after')
    @classmethod
    def _no_todo(cls, v: str, info) -> str:
        if v.startswith('TODO'):
            raise ValueError(f"{info.field_name} must not be a TODO placeholder")
        return v


# ---------------------------------------------------------------------------
# Image strategy
# ---------------------------------------------------------------------------

class ImageStrategyConfig(BaseModel):
    """How to extract image URLs from a detail page."""
    model_config = ConfigDict(extra='forbid')

    strategy: str = Field(
        pattern=r'^(dom_attribute|direct_src|direct_url|click_view_large_button|iiif_manifest|api_json|custom)$',
        description="Image extraction strategy type",
    )
    selector: str | None = None
    attribute: str | None = None  # e.g. "href", "src", "data-src"


# ---------------------------------------------------------------------------
# Evidence record
# ---------------------------------------------------------------------------

class EvidenceRecord(BaseModel):
    """Pointer to a saved HTML page or response from the discovery phase."""
    model_config = ConfigDict(extra='ignore')

    evidence_id: str = Field(description="Unique identifier within a run")
    stage: str = Field(description="e.g. 'home', 'search_page_1', 'search_page_2', 'item'")
    requested_url: str
    observed_url: str = Field(description="Final URL after redirects")
    file_path: str = Field(description="Path to saved HTML or response")
    sha256: str | None = None


# ---------------------------------------------------------------------------
# Main site spec
# ---------------------------------------------------------------------------

class SiteSpec(BaseModel):
    """Validated site adapter specification.

    This is the canonical configuration produced by the codegen pipeline.
    A valid SiteSpec is necessary but not sufficient for a 'ready' adapter;
    it must also pass offline and online validation.
    """
    model_config = ConfigDict(extra='allow')  # allow extra for forward compat

    schema_version: int = 1
    site_id: str = Field(description="Normalized identifier: ^[a-z][a-z0-9_]*$")
    site_label: str = Field(min_length=1, description="Human-readable site name")
    entry_url: str = Field(min_length=1, description="User-provided entry/home URL")
    search: SearchConfig
    pagination: PaginationConfig | None = None
    items: ItemSelectors | None = None
    images: ImageStrategyConfig | None = None
    allowed_host_suffixes: list[str] = Field(default_factory=list)

    @field_validator('site_id')
    @classmethod
    def _site_id_format(cls, v: str) -> str:
        if not re.match(r'^[a-z][a-z0-9_]*$', v):
            raise ValueError(f"site_id must match ^[a-z][a-z0-9_]*$, got {v!r}")
        return v


# ---------------------------------------------------------------------------
# Validation report
# ---------------------------------------------------------------------------

class ValidationCheck(BaseModel):
    """Single check result within a validation report."""
    model_config = ConfigDict(extra='ignore')

    gate: str = Field(description="e.g. 'structure', 'offline_search', 'live', 'integration'")
    check_id: str = Field(description="e.g. 'selector_match', 'url_consistency'")
    status: str = Field(pattern=r'^(passed|failed|not_run|blocked)$')
    error_code: str | None = None
    message: str = ''
    field_path: str | None = None
    expected: object | None = None
    actual: object | None = None
    evidence_refs: list[str] = Field(default_factory=list)
    retryable: bool = False


class ValidationReport(BaseModel):
    """Structured validation output for a candidate adapter."""
    model_config = ConfigDict(extra='ignore')

    run_id: str | None = None
    candidate_version: str | None = None
    site_id: str
    overall_status: str = Field(pattern=r'^(passed|failed|blocked|unsupported)$')
    checks: list[ValidationCheck] = Field(default_factory=list)

    @property
    def passed_checks(self) -> list[ValidationCheck]:
        return [c for c in self.checks if c.status == 'passed']

    @property
    def failed_checks(self) -> list[ValidationCheck]:
        return [c for c in self.checks if c.status == 'failed']

    @property
    def blocked_checks(self) -> list[ValidationCheck]:
        return [c for c in self.checks if c.status == 'blocked']
