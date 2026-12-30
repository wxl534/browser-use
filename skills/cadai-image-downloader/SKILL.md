---
name: cadai-image-downloader
description: Runs and maintains the CADAL通用特藏平台 (tecang.cadal.edu.cn) image downloader through the root browser-use pipeline. Use for CADAI search navigation, batch image downloads, deduplication, resume state, and image_record.jsonl verification.
allowed-tools: Bash(python:*), Bash(uv:*), Bash(pwsh:*)
---

# CADAI Image Downloader

Use this skill when the target site is `tecang.cadal.edu.cn` and the required flow is:

`navigate_cadai_search_page` -> `download_current_cadai_search_page_images` -> `image_record.jsonl`

The CADAI implementation must use the same root runner and batch orchestration as IDP, LOC, and Kyohaku. Do not replace it with manual detail-page clicking, one-image-at-a-time LLM actions, or a separate downloader that bypasses `core/batch_download.py`.

## Canonical Components

- `sites/cadai.py`
  - Pydantic action parameter models
  - CADAI host and item-link registration
- `adapters/cadai.py`
  - `CADAIAdapter`
  - canonical search URL construction and parsing
  - search-result extraction
  - detail-page image and metadata resolution
- `tool_actions/navigate_cadai_search_page.py`
  - navigates to a canonical CADAI search page
  - writes `cadai_progress.json`
- `tool_actions/download_current_cadai_search_page_images.py`
  - delegates to the shared batch runner
- `core/batch_download.py`
  - site-independent extraction, concurrent downloading, hashing, deduplication, JSONL recording, and page progress
- `adapters/registry.py`
  - resolves `CADAIAdapter` from the current `tecang.cadal.edu.cn` URL
- `runner.py`
  - supervisor that repeatedly starts clean worker processes and resumes from persistent state

## Required Runtime Flow

1. Configure the task with a CADAI keyword, target count, output directory, and allowed hosts.
2. Navigate with `navigate_cadai_search_page`, never by hand-building a URL in an Agent prompt.
3. Call `download_current_cadai_search_page_images` for the current result page.
4. Let the shared runner:
   - extract `div.list-item` entries from the result page;
   - resolve cover image URLs (photo_{id}_cover.jpg) via three-tier strategy;
   - download concurrently;
   - validate image bytes;
   - deduplicate by URL, source, and content hash;
   - append `image_record.jsonl`;
   - update `cadai_progress.json` and `cadai_page_progress.json`.
5. When the page is consumed, navigate to the next page and repeat.
6. Stop only when the validated downloaded-record count reaches `target_count`.

## CADAI URL Rules

Canonical search URLs use:

```text
https://tecang.cadal.edu.cn/index/list?listType=TitleList&sortWord=_score%3A1&keyword={keyword}&pageNum={page}&pageSize={limit}
```

Normalize whitespace in keywords. Clamp `page` to at least `1` and `pageSize` to `1..100`.

## Item Link Pattern

On search result pages, item cards appear as:

```html
<div class="list-item">
  <div class="list-item-inside">
    <img class="view-img" src="./CADAL通用特藏平台_files/photo_12345_cover.jpg">
    <span class="list-title">Title Text</span>
    <div class="list-content">...</div>
  </div>
</div>
```

Extract the photo ID (e.g. `12345`) from the image filename pattern `photo_{id}_cover.jpg`.

## Image Resolution Rules

Resolve images in this order:

1. **Thumbnail from search results** -- The search result page already has cover images (`photo_{id}_cover.jpg`). Construct the absolute URL as `https://tecang.cadal.edu.cn/photo_{id}_cover.jpg`.

2. **Detail page cover image** -- Navigate to the detail page and extract the cover image from `.img-content img`.

3. **Photo ID derivation** -- If only the photo ID is available, construct the URL directly: `https://tecang.cadal.edu.cn/photo_{id}_cover.jpg`.

CADAI image URL naming convention:

```text
https://tecang.cadal.edu.cn/photo_{id}_cover.jpg  -- cover image (target for download)
```

Reject untrusted hosts. The default allowed suffix is:

```text
cadal.edu.cn
```

Always preserve the item page URL as the referer and record the resolved image URL and metadata.

## Metadata Extraction

From the detail page (`/collection/bookDetail/{collectionId}/{itemId}=?pdfKeyword=`), extract:

- **Title**: `.bookTitle span` text
- **Table fields**: `.proList-item` rows (责任者, 年份, 空间范围, 主题词, 照片尺寸, 照片格式, 来源, 权限)
- **Cover image**: `.img-content img[src]`

On search result cards (`div.list-item`), extract:

- **Title**: `.list-title` text
- **Thumbnail**: `img.view-img[src]`
- **Content**: `.list-content` text
- **Photo ID**: extracted from `photo_{id}_cover` pattern in image src

## Cloudflare / Session Handling

CADAI (tecang.cadal.edu.cn) does not currently use Cloudflare protection. Standard browser session handling applies.

Never share or commit `cf_storage.json`, proxy credentials, cookies, or other session secrets.

## Recommended Commands

Render a CADAI task without starting the browser:

```powershell
Set-Location D:\desktop\1\browser-use-main
& .\.venv\Scripts\python.exe .\scripts\render_task.py `
  --keyword "si" --target 100 --site "https://tecang.cadal.edu.cn/"
```

Run the CADAI supervisor through the canonical root runner:

```powershell
Set-Location D:\desktop\1\browser-use-main
& .\.venv\Scripts\python.exe .\scripts\render_task.py `
  --keyword "si" --target 100 --site "https://tecang.cadal.edu.cn/"
# then start runner.py with the rendered task_config.json
```

The task config (`task_config.json`) should set:

```json
{
  "keyword": "si",
  "target_count": 100,
  "site_url": "https://tecang.cadal.edu.cn/",
  "site_label": "CADAI CADAL通用特藏平台",
  "site_id": "cadai",
  "allowed_hosts": ["cadal.edu.cn"],
  "mode": "idp_batch",
  "force_generic": false,
  "item_selector": ""
}
```

## Verification Checklist

Before declaring success, verify:

- the current URL matches `tecang.cadal.edu.cn` and contains `/index/list` with `listType` parameter;
- `CADAIAdapter` imports successfully;
- the result page yields `div.list-item` entries with photo IDs;
- `ImagesCache` contains valid image files;
- `image_record.jsonl` contains records with `status: "downloaded"`;
- the record count, not the raw file count, is used for the target;
- `cadai_progress.json` and `cadai_page_progress.json` advance monotonically;
- rerunning does not create duplicate records for the same image or source;
- the browser session uses a compatible user-agent.

Useful smoke checks:

```powershell
Set-Location D:\desktop\1\browser-use-main
& .\.venv\Scripts\python.exe -c "from adapters.cadai import CADAIAdapter; print(CADAIAdapter().build_search_url('si', 1, 50))"
```

Expected output:

```
https://tecang.cadal.edu.cn/index/list?listType=TitleList&sortWord=_score%3A1&keyword=si&pageNum=1&pageSize=50
```

## Extension Rules

When changing CADAI behavior:

- keep site-specific logic in `CADAIAdapter` or `sites/cadai.py`;
- keep orchestration and persistence in shared `core/` code;
- keep Agent-facing actions in `tool_actions/`;
- update adapter registration if the URL pattern changes;
- preserve `image_record.jsonl` compatibility and resume semantics;
- do not copy IDP, LOC, or Kyohaku code into a second CADAI runner;
- do not make `tools_registry.py` depend on CADAI-specific DOM rules.

## Source HTML Reference

Real HTML samples used to build and verify the adapter live in `CADAI/source/`:

- `source1.html` -- search home page (`/index/list?listType=TitleList&sortWord=_score%3A1`)
- `source2.html` -- search result page (search for "si")
- `item.html` -- item detail page (`/collection/bookDetail/TdYjzNSbXNA=/Nh8WHXqb91g=?pdfKeyword=`)

Refer to these when debugging extraction scripts or updating selectors.
