# IDP crawler

This is a standalone, deterministic crawler for IDP image records. It uses Scrapling for browser/session work and a small SQLite state store for resumable business state. It does not import the parent project or require an LLM/API key.

```powershell
uv sync
uv run python -m idp_crawler --help
uv run python -m idp_crawler run --keyword "temple" --target 50 --output data/runs/temple
uv run python -m idp_crawler validate --run-dir data/runs/temple
```

方案 C 已集成到 `run`：程序优先复用输出目录中的 `cf_storage.json`；缺失或临近过期时，使用 Scrapling `StealthyFetcher` 和 `solve_cloudflare=True` 取证，保存 `cf_clearance`、过期时间和取证 User-Agent。搜索和 manifest 请求会复用同一组 cookies、User-Agent 与代理；遇到 403/429 会有限刷新一次。

```powershell
uv run python -m idp_crawler run --keyword "temple" --target 50 `
  --output data/runs/temple --proxy "http://127.0.0.1:8080" `
  --cf-storage-state data/runs/temple/cf_storage.json
```

`cf_clearance` 与出口 IP 绑定，取证和后续访问必须使用同一代理。若只想测试不经过方案 C 的流程，可传 `--no-cf`。

The offline test suite covers configuration fingerprints, IIIF v2/v3 parsing, IDP identity normalization, filename safety, SQLite transactions, streaming image validation, and resume behavior:

```powershell
uv run pytest
```

Live IDP access is deliberately opt-in and requires a locally installed Scrapling browser backend. The first implementation records a clear blocked result when live page verification cannot be completed; it never treats a URL parameter alone as proof that the site's page-size setting was applied.
