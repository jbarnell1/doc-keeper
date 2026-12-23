# Roadmap

Build order and status. Each phase is one pull request. "Done when" is the verification bar.

## Phase 1: Foundation ✅
- [x] Python project (uv, ruff, pytest), config, logging, `dk` CLI
- [x] SQLite schema v1 with versioned migrations, FTS5 + trigram + sqlite-vec index tables
- [x] Durable job queue + runner with retry, defer and GPU gating
- [x] Owner-tunable settings registry
- [x] Docs harness (CLAUDE.md, ARCHITECTURE, DECISIONS, ROADMAP, RUNBOOK, THIRD_PARTY), CI

**Done when:** tests and lint pass locally and in CI.

## Phase 2: Vault ✅
- [x] Paperless-ngx 3.2.1 compose (SQLite + Valkey), readable filename format, 127.0.0.1:8020
- [x] Owner SSO via Tailscale identity header; `keeper` service account + token
- [x] Bootstrap: document types, tags, custom fields (`expires_on`, `issued_on`, `amount`, ...)
- [x] Typed Paperless client (upload, task poll, documents, metadata, patch) with tests
- [ ] Tailnet serve `:10020` (owner step: `deploy/owner/tailscale-serve.ps1`, needs admin)

**Done when:** a file uploaded through the client appears in Paperless with matching checksum.

## Phase 3: Phone app and capture ✅
- [x] Web shell at `/docs` (root-path aware), design system, installable manifest with share target
- [x] Capture flow: multi-page camera, file/PDF pick, share sheet, hints (type, title, note)
- [x] Offline queue in IndexedDB + service worker, idempotent `POST /api/captures` (ADR-018)
- [x] Worker: upload job (img2pdf for multi-page), task polling, checksum verification
- [x] Launcher (`deploy/keeper.sh`), supervisor for the worker, boot task hook (ADR-020)
- [x] Owner: run `deploy/owner/tailscale-serve.ps1` elevated, then install the PWA on the Pixel
- [x] Person and thing hints on capture (landed with Phase 6)
- [x] Choose photos: Android Photo Picker with multi-select; save as one document or one per photo
- [x] Desktop: drop or paste files on Capture; a launcher page for every app (ADR-040)
- [x] Word, Excel, PowerPoint, OpenDocument, RTF and email files, converted by the vault (ADR-041)
- [x] Edit a document's details in Keeper, written to the vault first (ADR-036)

**Done when:** a photo taken on the Pixel lands in Paperless with the same SHA-256.

## Phase 4: Reading ✅
- [x] Sync from Paperless (cursor on `modified`) every 2 min; hourly reconcile for removed docs
- [x] Page rendering (pdfium, EXIF, HEIC), model-sized images; GPU gate (ADR-013)
- [x] AAMVA barcode and MRZ readers; transcription + structured extraction; grounding (ADR-022)
- [x] Write-back to Paperless respecting owner edits (ADR-023); review list; document page
- [x] Re-read on demand and after pipeline upgrades (ADR-024); live evaluation suite
- [ ] Suggestions to link things, vehicles and subscriptions (lands with Phase 6)

## Phase 5: Search and browse ✅
- [x] Card + windowed chunks, qwen3-embedding vectors, index job, vector backlog (ADR-025)
- [x] Hybrid search: stemmed words + trigram numbers + meaning, RRF, filters, safe queries
- [x] Documents tab: live search, type-group and expiring chips, thumbnails, highlighted snippets
- [x] `dk reindex`; reconcile indexes anything never indexed
- [x] Full-screen page viewer: tap a document's picture to read it, zoom and page through it
      (ADR-049)

## Phase 6a: Things ✅
- [x] Household members, places, things / vehicles / property (Homebox fields; ADR-014, ADR-027)
- [x] Link documents to things and people (vault person tags, auto-link by name; ADR-026)
- [x] Upkeep plans and work log with next-due dates and vehicle odometer
- [x] Things in search; Make this a thing from a receipt; person and thing on the capture screen
- [x] Settings page: household, places, owner knobs, status

## Phase 6b: Plans, suggestions, reminders, report ✅
- [x] Plans (insurance, subscriptions, memberships, utilities, loans, accounts) with renewals
- [x] Suggestions from readings (ADR-028)
- [x] Coming up: expiries, warranty ends, renewals, upkeep due; snooze and done (ADR-029)
- [x] Value / insurance report, page and Homebox-compatible CSV (ADR-031)

## Phase 7: Assistant ✅
- [x] MCP server (SDK v2, loopback) with 9 tools: search, get_document, find_documents,
      coming_up, get_thing, list_things, list_plans, log_upkeep, link_document_to_thing
- [x] Agent loop on qwen3.5:9b: streamed answers, step cap with forced answer, sources
      (removed, ADR-043)
- [x] Chat sheet on every page (floating button, starters, interim narration muted)
      (removed, ADR-043)
- [x] Audit log of questions, tools and answers; live evaluation suite (ADR-033; removed with
      the chat, ADR-043)
- [x] Finds things by loose names; reads the part of a manual that answers (ADR-037)
- [x] Page-aware answers: thumbnails of the quoted pages, and the model sees them (ADR-038;
      the chat side removed, ADR-043; `get_document` still returns page numbers)
- [x] Keeper's tools connected to Open WebUI, the household chat (ADR-043)
- [x] Remove Keeper's own chat sheet and `/assistant` routes (ADR-043)
- [x] Ask page: saved conversations, Auto routing, changes with Confirm, page pictures, GPU
      gateway priority (ADR-048)

## Phase 8: Durability ✅
- [x] Nightly Paperless export + database snapshot + restic, each step recorded (ADR-035)
- [x] Weekly prune and vault integrity check; monthly read-back check
- [x] `dk backup verify`: restore and re-hash every original (passed on the first real run)
- [x] Weekly email digest and urgent reminders, titles and dates only (ADR-034)
- [x] Owner scripts: B2 setup, optional watchdog; runbook with restore and rebuild drills
- [ ] B2 copy goes live when the owner runs `deploy/owner/setup-b2.sh` (Q-3)

## Later
- Clean-scan derivatives stored as Paperless document versions (perspective correction).
- Move Listener to qwen3.5:9b so both apps share one resident model (Q-5).
- Barcode/QR product lookup from a photo of a label.
