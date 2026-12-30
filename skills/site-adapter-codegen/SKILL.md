---
name: site-adapter-codegen
description: Semi-automatically generates a browser-use SiteAdapter scaffold from a representative URL and saved home, search-results, and item-detail HTML pages.
allowed-tools: Bash(python:*), Bash(uv:*), Bash(pwsh:*)
---

# Site Adapter Codegen

Use this skill when adapting a new image archive to the root browser-use batch pipeline.
The generator produces a reviewable scaffold for:

`navigate_<site>_search_page` → `download_current_<site>_search_page_images` → `image_record.jsonl`

It follows the rules in `.claude/agents/adapt-site.md` and keeps all page-state,
concurrency, deduplication, and JSONL persistence in the existing shared runner.

## Fully guided discovery

The root `runner.py` now exposes **适配新的网站（自动探索并生成 adapter）**.
Choosing it creates an isolated `generated/<host>/` workspace and `task1.md`,
then starts a dedicated discovery agent in `worker.py`. That agent:

1. enters the supplied URL and attempts the configured Cloudflare path;
2. checks whether the site can search images;
3. saves `source1.html`, `source2.html`, and `item.html`;
4. writes `discovery_result.json` with selector, URL-parameter, metadata, and
   image-resolution decisions;
5. invokes this code generator with those decisions.

The result remains a scaffold for review. A site that cannot provide image
search results exits early and is reported to the user; it is not registered
as a downloader.

After code generation, the guided runner compiles the generated files, installs
the adapter/site/tool actions and registry imports into the root project, and
asks for a target count. It then launches the root runner in `idp_batch`
compatible mode for the discovered site using isolated
`generated/<host>/Images/ImagesCache` output. Existing files are backed up in
`generated/<host>/adapter/install_backup/` and the installation is recorded in
`INSTALLED.json`.

The discovery agent never downloads images and never modifies production
adapter files. It uses a separate browser-use `Tools` instance with only
source-saving, discovery-reporting, and decision-writing actions.

## Inputs

Provide:

- a representative search URL, including real query/page/limit parameters when possible;
- saved home/landing HTML (optional but useful for host and asset discovery);
- saved search-results HTML;
- saved item-detail HTML.

Static HTML cannot safely reveal SPA request parameter names, the semantic item-card
boundary, or the site's original-to-large-image transformation. Those choices are
therefore emitted as candidates or TODO values for review.

## Generate a scaffold

From the project root:

```powershell
& .\.venv\Scripts\python.exe .\scripts\site_codegen.py generate `
  --url "https://example.org/search?q=temple&page=1&limit=25" `
  --home-html .\sources\home.html `
  --search-html .\sources\search.html `
  --detail-html .\sources\detail.html `
  --output .\generated\example
```

Optional:

```powershell
--site-id example
--site-label "Example Archive"
```

The output contains:

```text
generated/example/
├── site_spec.json
├── REVIEW.md
├── adapters/example.py
├── sites/example.py
└── tool_actions/
    ├── navigate_example_search_page.py
    └── download_current_example_search_page_images.py
```

The guided workflow produces the same layout under:

```text
generated/<host>/
├── task1.md
├── source1.html
├── source2.html
├── item.html
├── discovery_result.json
└── adapter/
    ├── site_spec.json
    ├── REVIEW.md
    ├── adapters/<site>.py
    ├── sites/<site>.py
    └── tool_actions/
```

## Review before registration

Inspect `site_spec.json` and the generated adapter. Confirm:

1. `keyword_param`, `page_param`, and `limit_param`;
2. the item-card selector;
3. the detail-page title and metadata selectors;
4. the large-image URL strategy;
5. allowed image host suffixes;
6. whether the site uses IIIF and should extend `IIIFAdapter` instead.

The guided runner performs this registration automatically after compilation.
Review `REVIEW.md`, `site_spec.json`, and `INSTALLED.json`; restore the backup
and remove the generated registration if the smoke run identifies incorrect
selectors or image rules. For a non-destructive scaffold, omit
`--install-root` when invoking `site_codegen.py` manually.

## Safety and validation

- The generator never downloads from the target site.
- It never writes cookies, proxy settings, or secrets.
- It does not overwrite existing files unless the output directory is explicitly
  removed or replaced by the caller.
- Run `python -m py_compile` on all generated Python files.
- Run the focused adapter tests, then the repository tests.
- Perform a small live run with a low target count before enabling unattended
  `runner.py` execution.

The generated implementation is deliberately conservative: image URLs are
collected from detail-page DOM images and must be refined when the site exposes
IIIF manifests, JS data objects, signed URLs, or thumbnail-to-original rules.
