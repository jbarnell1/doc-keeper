# Doc Keeper architecture

What the system is and how the parts fit. Rationale lives in [DECISIONS.md](DECISIONS.md); this
file links to the ADR instead of repeating it.

## One-paragraph summary

Two cooperating services on the homelab. **Paperless-ngx** (pinned, Docker, SQLite) is the vault:
it stores every original byte-for-byte, OCRs it, converts Office files and emails to PDF with
its Tika and Gotenberg containers (ADR-041), keeps checksums, serves a full desktop UI, and
exports everything to plain files nightly (ADR-008). **Keeper** (this repo, FastAPI + SQLite) is the
part built for this household: the phone PWA at `/docs/`, the capture queue, vision extraction on
the RTX 4070 Super, ID barcode/MRZ parsing, the inventory (things, vehicles, property, maintenance,
subscriptions, people), reminders, hybrid search, the local MCP agent, and encrypted backups.

```
 Phone (Android PWA, tailnet)                       Desktop browser (tailnet)
   | camera / share sheet / file pick                  |
   | offline queue (IndexedDB + SW)                    |
   v                                                   v
 docs node :443 /docs  ──>  Keeper web :8021           paperless node :443 ──> Paperless :8000
                                    |  ^                                            ^   |
                       supervises   |  | pages                            REST API  |   | consumes, OCR,
                                    v  |                                 (token)    |   | checksums,
                       Keeper worker ──────────────────────────────────────────────┘   | archive PDF
                         jobs: upload, sync, enrich, index, digest, backup              |
                                    |                                                   v
                       Keeper MCP :8766 <── Open WebUI     GPU gateway ──> Ollama   media (ext4)
                                    |                         qwen3.5:9b, qwen3-embedding
                       keeper.db (SQLite + FTS5 + sqlite-vec, ext4)
                                    |
             nightly: Paperless export + keeper.db snapshot ──> restic ──> local repo + Backblaze B2
```

## Responsibilities (who owns what)

| Concern | Owner | Notes |
|---|---|---|
| Original files, OCR text, archive PDF/A, thumbnails | Paperless | Originals never modified (ADR-012) |
| Title, document type, correspondent, tags, custom fields | Paperless | Keeper writes them after extraction |
| Full desktop document UI, bulk edit, saved views | Paperless | `https://paperless.example.ts.net` |
| Phone capture, share target, offline upload queue | Keeper | `/docs/` PWA |
| Vision extraction, ID barcode + MRZ parsing, grounding | Keeper | GPU-gated, one queue (ADR-013) |
| Things, vehicles, property, locations, people | Keeper | Homebox-style field list (ADR-014) |
| Maintenance schedules + log, subscriptions/policies | Keeper | |
| Reminders and email digest | Keeper | Expiries, warranties, renewals, maintenance |
| Page pictures and the full-screen page viewer | Keeper | Drawn from the original on demand into `derived/pages` (ADR-038, ADR-049) |
| Hybrid search index (FTS5 + trigram + vectors) | Keeper | Mirror of Paperless content + Keeper records (ADR-015) |
| Agent (Ask page; MCP server for Open WebUI) | Keeper | Models on the 4070 via the GPU gateway (ADR-016, ADR-043, ADR-048) |
| Backups | Keeper | Paperless export + DB snapshot, restic (ADR-005, ADR-009) |

Paperless is the source of truth for documents. Keeper refers to a document by its Paperless id and
never keeps a second permanent copy of an original; the capture staging area is transient.

## Storage layout (ADR-009, ADR-046, ADR-047)

Production runs on lab (Ubuntu Server, ADR-047); `S` is the stack folder `/srv/stacks/docs`.
The NTFS HDD that was the media PC's F: is mounted at `/mnt/data` and linked as `/mnt/f`.

| Path | Filesystem | Contents | Backed up |
|---|---|---|---|
| `S/data/paperless/{data,media,consume,valkey}` | ext4 | Paperless DB, originals, archive PDFs | via export |
| `/mnt/f/doc-keeper/paperless-export/` | NTFS (F:) | Nightly export: originals with readable names + per-document manifests (SHA-256) | restic |
| `S/data/keeper/keeper.db` | ext4 | Keeper database | snapshot then restic |
| `S/data/keeper/{staging,derived,logs}` | ext4 | Transient uploads, page renders, thumbnails cache, logs | no (rebuildable) |
| `/mnt/f/doc-keeper/keeper-db/` | NTFS (F:) | Nightly integrity-checked DB snapshots (keep 14) | restic |
| `/mnt/f/doc-keeper/restic-local/` | NTFS (F:) | Local restic repository | it is the backup |
| `S/secrets/` | ext4 | Keeper env, Paperless secret key, restic password, rclone config (mode 700) | lab Backrest |
| `C:\doc_keeper_data\restic-local` (gpu-desktop) | NTFS | Nightly `restic copy` from lab, on another machine and drive (ADR-044, ADR-046) | it is the backup |
| `rclone:b2-doc-keeper:my-doc-keeper/restic` | Backblaze | Offsite restic repository (client-side encrypted, bucket-scoped key, ADR-035) | it is the backup |

The NTFS export means every original is browsable from Windows Explorer even if WSL, Docker, and
both apps are broken.

## Ingestion pipeline

1. **Capture (phone).** The PWA takes one or more photos (`capture=environment`), files, or a
   share-sheet hand-off (kept as a draft on the phone until confirmed). Files go into IndexedDB
   first, so a capture survives a dead connection, then upload as one *capture* with a
   client-generated UUID and a SHA-256 per file (ADR-018).
2. **Stage (Keeper web).** `POST /api/captures` stores files under `staging/<capture>/`, records
   SHA-256 per file, returns `201` immediately, and enqueues an `upload` job.
3. **Upload (worker).** Single image: uploaded as-is. Several images: combined into one PDF with
   img2pdf (lossless, JPEG bytes embedded unchanged). Posted to Paperless with an `inbox` tag;
   the Paperless task is polled until it yields a document id; the stored original's checksum is
   compared with ours (ADR-012). Staging is cleared after a successful match.
4. **Sync (worker, every 2 min).** Pulls documents modified since the last cursor, so documents
   added through the Paperless UI are enriched too. New or changed content enqueues `enrich`.
5. **Enrich (worker, GPU-gated; ADR-021 to ADR-024).**
   - Render pages (pypdfium2 / Pillow with EXIF orientation and HEIC), downscale for the model.
   - Deterministic reads first: PDF417 driver's-license barcodes (zxing-cpp, AAMVA), passport MRZ
     with check digits.
   - qwen3.5:9b reads the page image plus Paperless's OCR text as a hint and returns typed JSON
     (doc type, title, issuer, people, dates, amounts, identifiers, product/vehicle hints,
     warranty terms) (ADR-004).
   - Grounding: every extracted value is checked against the OCR text and transcription;
     unsupported values lower confidence and send the document to the review queue.
   - Code, not the model, computes derived dates (warranty end = purchase date + term).
   - Write-back: Paperless title, type, correspondent, tags (`person:*`, `needs-review`), custom
     fields (`expires_on`, `issued_on`, `amount`, `doc_number`). Poor Tesseract text on photos is
     replaced by the model's transcription.
   - Suggestions: link to an existing thing, create a thing from a receipt, create a subscription
     from a policy, vehicle from a VIN.
6. **Index (worker).** Chunk the document card + content, embed with qwen3-embedding:0.6b, write
   FTS5 (porter), FTS5 (trigram, for serials and model numbers) and `vec0` rows.

Every stage is idempotent and versioned (`pipeline_version`, model tag, prompt version), so a
better model later means "re-run enrich" without touching originals.

## Search (ADR-015)

Query → FTS5 porter BM25, trigram FTS, and vector KNN, each top-50 → Reciprocal Rank Fusion
(k=60) → structured filters (type, person, date range, has-expiry) → top results with snippets.
Things, vehicles and subscriptions are indexed in the same tables with a `kind`, so one search box
finds "dishwasher" the receipt and "dishwasher" the thing. Date and amount questions go through
structured SQL tools, not similarity search.

## Agent (ADR-016, ADR-043, ADR-048)

- **MCP server:** official `mcp` SDK, streamable HTTP on port 8766 (`mcp_host`: loopback in
  development, the stack's `apps` network in production, ADR-046), stateless.
- **Tools (9):** search, get_document, find_documents (type, group, person, year, expiry, amount
  order), coming_up, get_thing, list_things, list_plans, plus two writes: log_upkeep and
  link_document_to_thing (ADR-032).
- **Ask page:** `/ask` (the spark button on every page). Saved conversations per Tailscale
  login, a quick or deep model chosen per question, tools called in-process, and writes that
  wait for Confirm (`ask/`, ADR-048). Model calls go to the GPU gateway marked interactive.
- **Open WebUI:** the household chat on lab reaches the same nine tools over the
  `apps` network and runs its own model loop (ADR-043).
- **Safety:** document text is framed as untrusted data in prompts. SSN-like patterns are masked
  in snippets.

## Processes and ports (ADR-010, ADR-017, ADR-046)

All in lab's `docs` stack (`deploy/stack/compose.yaml`), Docker `restart: unless-stopped`.

| Process | Listens on | Notes |
|---|---|---|
| `keeper-ts`, `paperless-ts` (Tailscale sidecars, `tag:app`) | :443 on the tailnet | serve is the only way in; adds the identity header |
| Keeper web (uvicorn `--root-path /docs`) | 127.0.0.1:8021 in `keeper-ts` | container health check on `/healthz` |
| Keeper worker (jobs + scheduler) | none | supervised child of Keeper web |
| Keeper MCP server | 0.0.0.0:8766 in `keeper-ts` | reachable only on the `apps` Docker network, as `doc-keeper:8766` |
| Paperless webserver + workers | :8000 in `paperless-ts` | Keeper calls it as `paperless-ts:8000` |
| Valkey, Gotenberg, Tika | stack network only | |
| Ollama | gpu-desktop | through the GPU gateway, `https://gpu-desktop.example.ts.net:10434` |

Addresses: `https://docs.example.ts.net/docs` and `https://paperless.example.ts.net`. Nothing is
on Funnel.

## Scheduled work (worker)

| When | Job |
|---|---|
| every 2 min | Paperless sync |
| continuous | upload, enrich, index queues (enrich/index wait for the GPU gate) |
| 03:45 daily | Paperless export, Keeper DB snapshot, restic backup (local, then B2) |
| 08:00 Sunday | Email digest (expiring, renewals, maintenance due, review queue) |
| 08:00 daily | Urgent reminders (crossing 30 / 7 / 1 day thresholds) |
| 04:30 Sunday | Paperless sanity checker, `restic forget --prune` |
| every 30 days | `restic check --read-data-subset 5%` (read-back) |

## Code layout

```
src/doc_keeper/
  config.py          env + defaults (paths, ports, model tags)
  db/                connection, versioned SQL migrations, settings store, repositories
  jobs/              durable SQLite job queue, runner, scheduler, handler registry
  paperless/         typed REST client, bootstrap (taxonomy, custom fields), sync
  capture/           staging, PDF assembly, upload + checksum verification
  vision/            image decode/orient/resize, PDF render, barcodes, AAMVA, MRZ
  llm/               Ollama client (chat, JSON, embed, stream), JSON repair, GPU gate
  extract/           extraction schema, prompts, extractor, grounding, write-back
  index/, search/    chunking, embeddings, FTS/vector index, hybrid RRF search
  inventory/         things, locations, people, maintenance, subscriptions, links, reports
  reminders/         reminder computation, digest, mailer
  backup/            Paperless export, SQLite snapshot, restic
  agent/             MCP tools, MCP server
  ask/               Ask page: routing, tool loop, confirmed changes, conversations
  web/               FastAPI app, routes, templates, static (PWA)
  supervisor.py      child process supervision
  cli.py             `dk` command (migrate, bootstrap, reindex, backup, eval ...)
deploy/              Paperless compose, launcher, Tailscale + autostart scripts, owner setup
docs/                ARCHITECTURE, DECISIONS, RUNBOOK, ROADMAP, THIRD_PARTY
tests/               unit tests (fakes for Paperless and Ollama), opt-in live tests
```

Rules: web routes and MCP tools both call the same service functions (no logic in either);
repositories are the only code that writes SQL; every external system (Paperless, Ollama,
restic, SMTP) sits behind one client class with a fake for tests.
