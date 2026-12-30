---
name: kyohaku-image-downloader
description: Runs and maintains the Kyoto National Museum (Kyohaku KNM) image downloader through the root browser-use pipeline. Use for Kyohaku search navigation, batch image downloads, deduplication, resume state, and image_record.jsonl verification.
allowed-tools: Bash(python:*), Bash(uv:*), Bash(pwsh:*)
---

# Kyohaku Image Downloader

Use this skill when the target site is `knmdb.kyohaku.go.jp` and the required flow is:

`navigate_kyohaku_search_page` -> `download_current_kyohaku_search_page_images` -> `image_record.jsonl`

The Kyohaku implementation must use the same root runner and batch orchestration as IDP and LOC. Do not replace it with manual detail-page clicking, one-image-at-a-time LLM actions, or a separate downloader that bypasses `core/batch_download.py`.

## Canonical Components

- `sites/kyohaku.py`
  - Pydantic action parameter models
  - Kyohaku host and item-link registration
- `adapters/kyohaku.py`
  - `KyohakuAdapter`
  - canonical search URL construction and parsing
  - search-result extraction
  - detail-page image and metadata resolution
- `tool_actions/navigate_kyohaku_search_page.py`
  - navigates to a canonical Kyohaku search page
  - writes `kyohaku_progress.json`
- `tool_actions/download_current_kyohaku_search_page_images.py`
  - delegates to the shared batch runner
- `core/batch_download.py`
  - site-independent extraction, concurrent downloading, hashing, deduplication, JSONL recording, and page progress
- `adapters/registry.py`
  - resolves `KyohakuAdapter` from the current `knmdb.kyohaku.go.jp` URL
- `runner.py`
  - supervisor that repeatedly starts clean worker processes and resumes from persistent state

## Required Runtime Flow

1. Configure the task with a Kyohaku keyword, target count, output directory, and allowed hosts.
2. Navigate with `navigate_kyohaku_search_page`, never by hand-building a URL in an Agent prompt.
3. Call `download_current_kyohaku_search_page_images` for the current result page.
4. Let the shared runner:
   - extract `./{id}.html` item links from the result page;
   - resolve the best official large image URL (-L.jpg) via three-tier strategy;
   - download concurrently;
   - validate image bytes;
   - deduplicate by URL, source, and content hash;
   - append `image_record.jsonl`;
   - update `kyohaku_progress.json` and `kyohaku_page_progress.json`.
5. When the page is consumed, navigate to the next page and repeat.
6. Stop only when the validated downloaded-record count reaches `target_count`.

## Kyohaku URL Rules

Canonical search URLs use:

```text
https://knmdb.kyohaku.go.jp/eng/list.html?sf={keyword}&s8=1&limit={limit}&pageNo={page}
```

Normalize whitespace in keywords. Clamp `page` to at least `1` and `limit` to `1..100`.

Only accept result links matching `/eng/{digits}.html`. Ignore navigation, logo, language-switch, and pagination links.

## Item Link Pattern

On search result pages, item detail links appear as relative paths inside `div.result .item`:

```html
<div class="item" id="250">
  <div class="imgArea"><a href="./250.html"><img src="/art_images/205/204902_difile2-M.jpg"></a></div>
  <div class="txtArea"><h2 class="ttl"><a href="./250.html">Title</a></h2>...</div>
</div>
```

Extract the numeric ID (e.g. `250`) and construct the absolute URL as `https://knmdb.kyohaku.go.jp/eng/{id}.html`.

## Image Resolution Rules

Resolve images on the detail page in this order:

1. **Hidden `#_viewer` div** -- scan `<div id="_viewer">` for all `<img src="...-L.jpg">`.
   This is the most complete source, returning all images for a藏品 (typically 20-30+ for scroll paintings).
   The `#_viewer` div is styled `display: none` but present in the DOM.

2. **Thumbnail `data-i` attribute** -- scan `.thumbnail .item a img[data-i="...-L.jpg"]`.
   Each thumbnail `<img>` carries a `data-i` attribute pointing to the large image URL.

3. **Thumbnail URL derivation** -- if only a thumbnail URL is available (e.g. from search result
   card), replace the suffix:
   - `...difile2-M.jpg` -> `...difile2-L.jpg` (large image)
   - `...difile2-S.jpg` -> `...difile2-L.jpg` (large image)

Kyohaku image URL naming convention:

```text
/art_images/{dir}/{file}_difile{N}-S.jpg  -- small thumbnail
/art_images/{dir}/{file}_difile{N}-M.jpg  -- medium (search result card)
/art_images/{dir}/{file}_difile{N}-L.jpg  -- large (target for download)
```

Reject untrusted hosts. The default allowed suffix is:

```text
kyohaku.go.jp
```

Always preserve the item page URL as the referer and record the resolved image URL and metadata.

## Metadata Extraction

From the detail page (`/eng/{id}.html`), extract:

- **Title**: `.block.detail .ttl` text
- **Table fields**: `.overview table` rows (Designation, Artist, Category, Region, Period, Century, Year, Quantity, Materials, Dimensions, Museum No., Inscription by, Signature/Seals Etc, Donor)
- **Description**: `.commentary .cmt p` text
- **Region/Period annotation**: `.commentary .attn` text

On search result cards (`div.result .item`), extract:

- **Title**: `.ttl a` text
- **Artist**: `.name dd` text
- **Thumbnail**: `.imgArea img[src]`
- **Museum No, Region, Century, Category**: from `<dl class="overview">` `<dd>` elements by index
- **Designation tag**: `.cate span` text (国宝 / 重要文化財 etc.)

The total result count is parsed from `.count p` text: `"1-50 of 1,584"` -> `1584`.

## Cloudflare / Session Handling

Kyohaku (knmdb.kyohaku.go.jp) does not currently use Cloudflare protection. Standard browser session handling applies. If Cloudflare protection is added in the future, the same `fetch_cf_cookie.py` evidence script pattern used for LOC applies:

```powershell
& D:\desktop\1\browser-use-main\.venv\Scripts\python.exe `
  D:\desktop\1\browser-use-main\scripts\fetch_cf_cookie.py `
  "https://knmdb.kyohaku.go.jp/eng/list.html?sf=si&s8=1&limit=50&pageNo=1"
```

Use the generated storage state only when it contains a real `cf_clearance` cookie. A response with HTTP `403`, zero cookies, or no `cf_clearance` is not a successful pass.

Never share or commit `cf_storage.json`, proxy credentials, cookies, or other session secrets.

## Recommended Commands

Render a Kyohaku task without starting the browser:

```powershell
Set-Location D:\desktop\1\browser-use-main
& .\.venv\Scripts\python.exe .\scripts\render_task.py `
  --keyword "si" --target 100 --site "https://knmdb.kyohaku.go.jp/eng/"
```

Run the Kyohaku supervisor through the canonical root runner:

```powershell
Set-Location D:\desktop\1\browser-use-main
& .\.venv\Scripts\python.exe .\scripts\render_task.py `
  --keyword "si" --target 100 --site "https://knmdb.kyohaku.go.jp/eng/"
# then start runner.py with the rendered task_config.json
```

The task config (`task_config.json`) should set:

```json
{
  "keyword": "si",
  "target_count": 100,
  "site_url": "https://knmdb.kyohaku.go.jp/eng/",
  "site_label": "Kyohaku KNM",
  "site_id": "kyohaku",
  "allowed_hosts": ["kyohaku.go.jp"],
  "mode": "idp_batch",
  "force_generic": false,
  "item_selector": ""
}
```

## Verification Checklist

Before declaring success, verify:

- the current URL matches `knmdb.kyohaku.go.jp` and contains `list.html` with `sf` parameter;
- `KyohakuAdapter` imports successfully;
- the result page yields `/eng/{id}.html` entries;
- `ImagesCache` contains valid image files;
- `image_record.jsonl` contains records with `status: "downloaded"`;
- the record count, not the raw file count, is used for the target;
- `kyohaku_progress.json` and `kyohaku_page_progress.json` advance monotonically;
- rerunning does not create duplicate records for the same image or source;
- the browser session uses a compatible user-agent.

Useful smoke checks:

```powershell
Set-Location D:\desktop\1\browser-use-main
& .\.venv\Scripts\python.exe -c "from adapters.kyohaku import KyohakuAdapter; print(KyohakuAdapter().build_search_url('si', 1, 50))"
```

Expected output:

```
https://knmdb.kyohaku.go.jp/eng/list.html?sf=si&s8=1&limit=50&pageNo=1
```

If no Kyohaku-specific tests exist, run the repository test suite:

```powershell
pytest -q
```

## Extension Rules

When changing Kyohaku behavior:

- keep site-specific logic in `KyohakuAdapter` or `sites/kyohaku.py`;
- keep orchestration and persistence in shared `core/` code;
- keep Agent-facing actions in `tool_actions/`;
- update adapter registration if the URL pattern changes;
- preserve `image_record.jsonl` compatibility and resume semantics;
- add a targeted test for URL parsing, extraction, fallback resolution, or deduplication;
- do not copy IDP or LOC code into a second Kyohaku runner;
- do not make `tools_registry.py` depend on Kyohaku-specific DOM rules.

## Source HTML Reference

Real HTML samples used to build and verify the adapter live in `kyohaku.go/source/`:

- `source1.html` -- search home page (`/eng/`)
- `source2.html` -- search result page (`/eng/list.html?sf=si&s8=1&limit=50&pageNo=1`)
- `item.html` -- item detail page (`/eng/250.html`)

Refer to these when debugging extraction scripts or updating selectors.
