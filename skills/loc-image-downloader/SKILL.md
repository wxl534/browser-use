---
name: loc-image-downloader
description: Runs and maintains the Library of Congress Photos downloader through the root browser-use pipeline. Use for LOC search navigation, batch image downloads, Cloudflare session handling, deduplication, resume state, and image_record.jsonl verification.
allowed-tools: Bash(python:*), Bash(uv:*), Bash(pwsh:*)
---

# LOC Image Downloader

Use this skill when the target site is `www.loc.gov/photos` and the required flow is:

`navigate_loc_search_page` → `download_current_loc_search_page_images` → `image_record.jsonl`

The LOC implementation must use the same root runner and batch orchestration as IDP. Do not replace it with manual detail-page clicking, one-image-at-a-time LLM actions, or a separate downloader that bypasses `core/batch_download.py`.

## Canonical Components

- `sites/loc.py`
  - Pydantic action parameter models
  - LOC host and item-link registration
- `loc/adapters/loc.py`
  - `LOCAdapter`
  - canonical search URL construction and parsing
  - search-result extraction
  - detail-page image and metadata resolution
- `tool_actions/navigate_loc_search_page.py`
  - navigates to a canonical LOC search page
  - writes `loc_progress.json`
- `tool_actions/download_current_loc_search_page_images.py`
  - delegates to the shared batch runner
- `core/batch_download.py`
  - site-independent extraction, concurrent downloading, hashing, deduplication, JSONL recording, and page progress
- `adapters/registry.py`
  - resolves `LOCAdapter` from the current `www.loc.gov/photos` URL
- `runner.py`
  - supervisor that repeatedly starts clean worker processes and resumes from persistent state

## Required Runtime Flow

1. Configure the task with a LOC keyword, target count, output directory, and allowed hosts.
2. Navigate with `navigate_loc_search_page`, never by hand-building a URL in an Agent prompt.
3. Call `download_current_loc_search_page_images` for the current result page.
4. Let the shared runner:
   - extract `/item/` links from the result page;
   - resolve the best official image URL;
   - download concurrently;
   - validate image bytes;
   - deduplicate by URL, source, and content hash;
   - append `image_record.jsonl`;
   - update `loc_progress.json` and `loc_page_progress.json`.
5. When the page is consumed, navigate to the next page and repeat.
6. Stop only when the validated downloaded-record count reaches `target_count`.

## LOC URL Rules

Canonical search URLs use:

```text
https://www.loc.gov/photos/?q=<keyword>&sp=<page>&c=<limit>
```

Normalize whitespace in keywords. Clamp `page` to at least `1` and `limit` to `1..100`.

Only accept result links containing `/item/`. Ignore collection, navigation, logo, and recommendation links.

## Image Resolution Rules

Resolve images in this order:

1. `analytics.item` on the LOC detail page, preferring `v.jpg` and then `r.jpg`.
2. `#select-resource0 option[value]`.
3. Alternate image links.
4. Thumbnail URL derivation:
   - `_150px.*` → base image
   - `t.*` → base image
   - base + `v.jpg`, then base + `r.jpg`

Reject untrusted hosts and tiny branding assets. The default allowed suffixes are:

```text
loc.gov
tile.loc.gov
cdn.loc.gov
```

Always preserve the item page URL as the referer and record the resolved image URL and metadata.

## Cloudflare / Session Handling

The optional evidence script is:

```powershell
& D:\desktop\1\browser-use-main\.venv\Scripts\python.exe `
  D:\desktop\1\browser-use-main\scripts\fetch_cf_cookie.py `
  "https://www.loc.gov/photos/?q=china+buddhist"
```

Use the generated storage state only when it contains a real `cf_clearance` cookie. A response with HTTP `403`, zero cookies, or no `cf_clearance` is not a successful pass and must not be treated as a valid authenticated session.

If Cloudflare blocks the direct IP:

1. Use a trusted residential proxy.
2. Set `IDP_PROXY_SERVER` and, if needed, `IDP_PROXY_USERNAME` / `IDP_PROXY_PASSWORD`.
3. Run the evidence script and the browser runner through the same proxy and user-agent context.
4. Retry after the cookie is refreshed.

Never share or commit `cf_storage.json`, proxy credentials, cookies, or other session secrets.

## Recommended Commands

Render a LOC task without starting the browser:

```powershell
Set-Location D:\desktop\1\browser-use-main
& .\.venv\Scripts\python.exe .\loc\loc_new\scripts\run_loc_scraper.py `
  --keyword "china buddhist" --target 100 --render-only
```

Run the LOC supervisor through the canonical root runner:

```powershell
Set-Location D:\desktop\1\browser-use-main
& .\.venv\Scripts\python.exe .\loc\loc_new\scripts\run_loc_scraper.py `
  --keyword "china buddhist" --target 100
```

The dedicated LOC launcher prepares the LOC task and output paths, then starts the root `runner.py`. Running root `runner.py` directly is supported only when the current root `task.md`, `task_config.json`, and environment variables already describe the LOC job.

## Verification Checklist

Before declaring success, verify:

- the current URL matches `www.loc.gov/photos` and contains `q`;
- `LOCAdapter` imports successfully;
- the result page yields `/item/` entries;
- `ImagesCache` contains valid image files;
- `image_record.jsonl` contains records with `status: "downloaded"`;
- the record count, not the raw file count, is used for the target;
- `loc_progress.json` and `loc_page_progress.json` advance monotonically;
- rerunning does not create duplicate records for the same image or source;
- the browser session and any Cloudflare storage state use the same proxy/IP and compatible user-agent.

Useful smoke checks:

```powershell
Set-Location D:\desktop\1\browser-use-main
& .\.venv\Scripts\python.exe -c "from loc.adapters.loc import LOCAdapter; print(LOCAdapter().build_search_url('china buddhist', 1, 25))"
pytest -q -k loc
```

If no LOC-specific tests exist, run the repository test suite:

```powershell
pytest -q
```

## Extension Rules

When changing LOC behavior:

- keep site-specific logic in `LOCAdapter` or `sites/loc.py`;
- keep orchestration and persistence in shared `core/` code;
- keep Agent-facing actions in `tool_actions/`;
- update adapter registration if the URL pattern changes;
- preserve `image_record.jsonl` compatibility and resume semantics;
- add a targeted test for URL parsing, extraction, fallback resolution, or deduplication;
- do not copy IDP code into a second LOC runner;
- do not make `tools_registry.py` depend on LOC-specific DOM rules.

