# Third-party code and ideas

What Keeper runs, links, or adapts from other projects, with licenses. The repo is private and
not distributed; copied GPL code stays in clearly marked modules with its original notice
(ADR-008). From AGPL projects we take field lists and ideas only, never code.

## Run as services
| Project | License | Use |
|---|---|---|
| Paperless-ngx 3.2.1 | GPL-3.0 | Document vault, unmodified image |
| Valkey | BSD-3 | Paperless task broker |
| Ollama | MIT | Local model runtime (shared with Listener) |

## Python dependencies (direct)
| Package | License | Use |
|---|---|---|
| FastAPI, Starlette, uvicorn | MIT / BSD-3 | Web app |
| Jinja2 | BSD-3 | Templates |
| httpx | BSD-3 | HTTP clients |
| pydantic, pydantic-settings | MIT | Validation, config |
| sqlite-vec 0.1.9 | MIT / Apache-2.0 | Vector index in SQLite |

Later phases add: mcp (MIT), zxing-cpp (Apache-2.0), pypdfium2 (Apache-2.0/BSD-3), img2pdf
(LGPL-3.0, used as a library), pillow-heif (BSD-3), Pillow (MIT-CMU), rapidfuzz (MIT).

## Ideas and logic adapted (with source paths)
| From | License | What | Where in Keeper |
|---|---|---|---|
| Listener (own project) | private | GPU gate, PWA path hosting, tunables (the agent loop and SSE chat were removed, ADR-043) | `llm/`, `web/` |
| Paperless-ngx `documents/consumer.py`, `sanity_checker.py` | GPL-3.0 | Checksum verification and integrity-check approach (reimplemented) | `capture/`, `backup/` |
| Paperless-ngx `paperless_ai/prompts/classification.j2` | GPL-3.0 | Treat document text as untrusted data in prompts (idea) | `extract/prompts.py` |
| paperless-gpt `default_prompts/*.tmpl`, `ocr/llm_provider.go` | MIT | Vision transcription with OCR hint, fence stripping, retry | `extract/`, `llm/` |
| Homebox `ent/schema/entity.go`, `reporting/io_row.go` | AGPL-3.0 | Field list for things and `HB.*` CSV columns (no code) | `db/migrations/0001`, `inventory/reports.py` |
| qmd `src/store.ts` | MIT | FTS5 query sanitizing and RRF technique | `search/` |
| Alex Garcia, sqlite-vec hybrid search post | MIT | RRF SQL pattern | `search/hybrid.py` |
