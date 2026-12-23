# Decision Log (ADRs) and Open Questions

Short, dated records of *why* we chose something. Newest first. When a decision is reversed, add a
new entry rather than editing the old one. Other docs link here (`see ADR-00N`) instead of
restating rationale.

## Decisions

### ADR-049 - Tapping a document's picture opens its pages full screen in the app
**2026-12-23.** The owner found a manual from the phone while fixing the coffee machine, and
reading it meant downloading the PDF. Now every document picture opens a full-screen viewer
inside the app: the picture on the document page, the small ones in lists and search results,
and the quoted pages under an Ask answer. Pinch or double tap to zoom, drag to move, swipe or
use the arrows to change page, and X, Escape or the phone's Back to close. "Download original"
stays as the second choice.
- **Pictures:** the page pictures Keeper already draws (ADR-038, 1600 px) match a phone screen
  about one to one. Zoomed in past that, the viewer asks for a sharp copy of that one page
  (3200 px, at most 400 DPI of a PDF, never larger than a photo's own pixels), drawn from the
  untouched original on first request and cached beside the others. `GET /d/{id}/pages` gives
  the size of each page so a page is laid out before its picture arrives.
- **Viewer:** `viewer.js`, plain JavaScript and no library. The stage takes every touch itself,
  so zooming never depends on the browser's own page zoom. Opening adds one history entry so
  Back closes the viewer; the viewer handles that entry before htmx does, so the search page
  under it is not reloaded.
- **Ask answers** show the quoted pages as small pictures again, as ADR-038 described before
  the chat sheet was removed (ADR-043).
Limits kept: 60 pages per document (ADR-038; the viewer says so on the last page) and the
installed app stays in portrait. In development a 12-page scanned manual opened in about a
second the first time. Rejected: opening the PDF in the browser's viewer (on Android that is a
download, the problem being fixed); pdf.js in the app (more than 1 MB of script plus the whole PDF
over mobile data, and photos would still need a second path); drawing every page sharp up front
(four times the pixels for pages nobody zooms into); a plain page of pictures with the
browser's own pinch zoom (it zooms the whole app along with the picture).

### ADR-048 - Keeper's own Ask page returns, answered by the 4070 through the GPU gateway
**2026-11-11.** The owner wants a full AI page in Keeper, like SelfKept's, rather than a button
that opens Open WebUI. Keeper runs on lab (ADR-047) and every model call goes to gpu-desktop's GPU
gateway (ADR-046), which is the one AI worker all the household apps call.
- **Page:** `/ask` lists your conversations and starts new ones; `/ask/c/{id}` is one
  conversation with streamed replies, a chip for each lookup, and the documents it used as
  links. The spark button on every page opens it. A banner says when the 4070 is unreachable or
  busy with a game.
- **Saved conversations:** in Keeper's database, per Tailscale login (the `Tailscale-User-Login`
  header serve adds; "owner" without it), each person sees only their own. Deleted 90 days
  after their last message, and on request. They are in Keeper's backups like the rest of the
  database. `agent_log` stays unwritten.
- **Model choice:** Auto routing like Open WebUI's Auto pipe: a model held to a JSON schema
  sorts each question into quick (`qwen3.5:9b`) or deep (`qwen3.6:35b`); long questions go to
  the deep model, and a router failure falls back to the quick one. The quick model is also the
  router: on ten household questions it sorted 10 correctly where the pipe's `qwen3:4b` sorted 7
  (it sent "What expires soon?" to the 35B model, a 50 s answer), and it is already loaded. It
  has the same weights as Open WebUI's `qwen3.5-9b-tools` and reads documents too, so one copy
  stays in memory. All three are Settings knobs. Microsoft's new router was not considered
  further: it is a cloud service.
- **Tools:** the same functions the MCP server offers (ADR-032), called in-process, so the page
  works even when the MCP child is down. Two more, page only: add a thing, and set a document's
  expiry date (written to the vault first, ADR-036).
- **Changes need a tap:** when the model asks for a write (log upkeep, link a document, add a
  thing, set an expiry), Keeper stops, shows what it would do in plain words, and runs it only
  after Confirm. Code runs the write, not the model, and code writes the "Done" line.
- **GPU fairness:** chat requests carry `X-GPU-Priority: interactive`, and the gateway serves
  those before queued background work. While an answer is being written, Keeper's worker holds
  its own GPU jobs, so a document read does not slip in between two steps of an answer.
Open WebUI stays the household chat with Keeper's tools (ADR-043); this page is for the
archive. Rejected: a link to Open WebUI only (not what the owner asked for); letting the model
run writes directly (one misread word changes the record); a separate GPU worker beside the
gateway (two queues on one card). Partly supersedes ADR-043 (Keeper has a chat again).

### ADR-047 - The docs stack moves with the homelab to lab, a native Linux server
**2026-11-14.** The media PC's services, the docs stack among them, moved to `lab`: Ubuntu
Server 26.04 on its own hardware (i3-14100, 64 GB), with the 4 TB HDD (F:) moved across and
mounted at `/mnt/data`, linked as `/mnt/f`. Lab took over the media PC's tailnet name
(its old Windows hostname), because Pocket ID passkeys are bound to it, and the `media-pc` and
`apps-server` host aliases in the tailnet policy now point at lab's tailnet address, so the GPU
gateway grant (ADR-046) carries over unchanged. Nothing in the stack changed: same folder
(`/srv/stacks/docs`), same paths, same images. Only the way in changed: SSH lands directly on
Linux (user `homelab`, passwordless sudo), so `deploy.sh` runs `sudo remote-run.sh` instead of
going through `wsl -d homelab`. Rejected: keeping WSL on the media PC (Windows updates, the drvfs
layer and Hyper-V memory limits for no gain). Amends ADR-046 (host only; its other choices stand).

### ADR-046 - Keeper and Paperless run on the media PC; the 4070 is reached through the GPU gateway
**2026-11-09.** The owner's hosting rule is now: run everything on the media PC and use
gpu-desktop only for its RTX 4070 Super. Keeper and Paperless move to `/srv/stacks/docs` on the
media PC (WSL distro `homelab`), one folder that copies to the planned Linux box unchanged
(`move-stack.sh`). Measured from the media PC, sending AI work across the tailnet adds 1.3 ms per
round trip and about 37 ms per new connection, with the same generation speed.
- **Containers:** Keeper (web, with the worker and MCP server as children, ADR-010) is a
  container with a health check and `restart: unless-stopped`, replacing the Windows boot task,
  the watchdog and `keeper.sh` as the way it starts. Paperless keeps its four containers.
- **Addresses:** each has its own tailnet node, as a Tailscale sidecar tagged `tag:app`:
  `https://docs.example.ts.net/docs` (Keeper, still path-based, ADR-002) and
  `https://paperless.example.ts.net` (Paperless, owner sign-in by header as in ADR-011). The
  apps listen only inside their sidecar's network, so serve is still the only way in. Host ports
  8020, 8021 and 8766 go away (ADR-017).
- **GPU:** `ollama_url` points at gpu-desktop's GPU gateway
  (`https://gpu-desktop.example.ts.net:10434`), which only the media PC may reach. The gate
  (ADR-013) reads the gateway's `/gpu` (`gpu_status_url`). Locally an unreadable GPU still opens
  the gate; remotely it closes it, because "can't reach gpu-desktop" means jobs would fail, so
  they wait in the queue instead.
- **Tools for Open WebUI:** the MCP server binds `mcp_host` (default loopback; `0.0.0.0` in the
  container) on a Docker network shared only with the chat stack, so Open WebUI reaches it
  without it touching the tailnet (ADR-032, ADR-043). The cloud guard still blocks it.
- **Storage (ADR-009):** the Keeper database and Paperless data stay on ext4, under the stack
  folder. The recovery folder (Paperless export, database snapshots, local restic repository)
  moves to the media PC's F: drive (`/mnt/f/doc-keeper`), and the second on-site copy (ADR-044)
  flips direction to gpu-desktop so it stays on another machine. B2 is unchanged.
- **Vault commands:** export and the integrity check still run `pl.sh` (`docker compose exec`),
  so the Keeper container gets the Docker socket and the stack folder at the same path as on the
  host. That is the same power Keeper had through the docker group on gpu-desktop.
Rejected: Keeper on gpu-desktop with remote GPU only for others (breaks the owner's rule); SSH
to run models (a GPU queue behind HTTP is simpler and standard); Keeper as a systemd service in
the media PC's WSL (not a folder copy, and a systemd reload there has broken Jellyfin's encoder
before); exporting through the Paperless API (it has no export endpoint). Supersedes the host,
port and launch parts of ADR-002, ADR-010 and ADR-017, the paths in ADR-009, and the direction
of ADR-044. Migration plan: https://claude.ai/artifact/Lc6g9KB9Q9SDyEP5U1Fk6u.

### ADR-045 - WSL back to a 16 GB cap; caches go back to Windows; models unload after 2 minutes
**2026-11-01.** With WSL allowed 24 GB (ADR-042), gpu-desktop stuttered: loading the 35B model
left about 12 GB of Linux file cache that WSL never handed back, so `vmmemWSL` sat near 9 to 13 GB
while Windows had under 6 GB free. `%USERPROFILE%\.wslconfig` now caps WSL at 16 GB and sets
`autoMemoryReclaim=dropcache`, so cached memory returns to Windows once WSL goes idle; the shared
Ollama service gets `OLLAMA_KEEP_ALIVE=2m` (a systemd drop-in), so a model nobody asked for a
specific keep-alive on unloads two minutes after its last use. Keeper's own short keep-alive
(ADR-013) is unchanged. Checked: qwen3.6:35b still loads under the cap (9.8 GB, 98% on the GPU)
and everything came back after the restart; steady-state use inside WSL is about 3 GB. Rejected:
`autoMemoryReclaim=gradual` (released memory too slowly to help) and staying at 24 GB.
Supersedes the memory part of ADR-042.

### ADR-044 - A second on-site copy of the backups on the media PC
**2026-10-31.** The local restic repository (`/mnt/c/doc_keeper_data/restic-local`) sits on
gpu-desktop's C: drive, the same drive as Keeper and Paperless, so one failed drive would take the
documents and their only on-site backup together. Every night at 04:15, after the 03:45 backup, a
homelab job outside this repo (`C:\pwa-autostart\backup\doc-keeper-copy.sh`) runs `restic copy`
of each new snapshot into a repository on the media PC's backup drive
(`F:\backups\restic-doc-keeper`), reached over SFTP through Windows' `ssh.exe`. It uses the same
password file and copied chunker parameters, so it restores exactly like the original and each
night moves only new data; on Sundays it applies the same retention as the weekly prune
(ADR-035). A full restore from the copy was verified on 2026-10-31 (database integrity ok, all 57
documents). B2 stays the off-site copy (ADR-005, ADR-035). Rejected: a third repository written by
Keeper itself (more code and settings for the same result) and copying the repository folder as
files (not restorable without copying it back first).

### ADR-043 - Open WebUI is the household chat; Keeper's tools join it
**2026-10-30.** The owner wants one place to ask about everything on the homelab (documents,
health, photos, movies, status), so Open WebUI replaces Keeper's own chat sheet. Open WebUI runs on
the same box (WSL Docker, host network) and only talks to the local Ollama, so document text still
never leaves the machine, which was the point of ADR-007. Keeper's MCP server is unchanged
(loopback 127.0.0.1:8766, no auth, ADR-032); Open WebUI connects to it over loopback as a tool
server named "Doc Keeper" with no access grants, which Open WebUI treats as admin only, so only
the owner's account sees it. The two write tools (log_upkeep, link_document_to_thing) stay
available. Open WebUI keeps chat history, including tool results, in its own database, which is
outside Keeper's backups and its masking only covers what the tools return. Keeper's chat sheet
stays until a follow-up PR removes it and its `/assistant` routes. Rejected: keeping two chats
(two places to ask, two prompts to maintain), and publishing the MCP server on the tailnet (not
needed; Open WebUI is on the same box). Supersedes ADR-007.

### ADR-042 - Shared Ollama on 0.40.x; WSL gets 24 GB
**2026-10-30.** The Ollama service Keeper shares with Listener and Open WebUI moved from 0.30.4
to 0.40.13, because the household chat (Open WebUI) adds gemma4:12b and qwen3.6:35b and their
manifests refuse to load on 0.30. WSL memory went from the default 15 GB to 24 GB of the 32 GB
(`%USERPROFILE%\.wslconfig`) so the 35B mixture-of-experts model can keep its experts in RAM.
Keeper's models do not change (ADR-003). Checked after the upgrade: Keeper, Listener and
embeddings answer, and qwen3.5 with `think:false` now honors the `format` schema, returning plain
JSON; ADR-004's lenient parse stays as a safety net. Known gap: qwen3.6:35b fills the 12 GB card
and is loaded by Open WebUI outside Keeper's GPU gate (ADR-013), so a Keeper job that arrives
while it is resident waits for Ollama to swap models. Rejected: staying on 0.30 (no new models),
a second Ollama instance for chat (two servers fighting over one GPU).

### ADR-041 - Word, Excel, PowerPoint, OpenDocument, RTF and email files
**2026-10-07.** Important papers arrive by email as Word or Excel attachments, or are the email
itself. The vault now runs Paperless's own converters (Tika 3.3.1.0 for text, Gotenberg 8.37
for the PDF copy; the versions Paperless 3.2.1 pins), on the compose network only. Gotenberg
renders emails with JavaScript off and nothing fetched from the internet. Keeper tells these
files by their bytes (`doc_keeper.filetypes`: zip contents for Office Open XML and OpenDocument,
the name only for legacy `.doc`/`.xls`/`.ppt`, headers for `.eml`) and keeps each one whole as its
own document: the capture screen turns "own document" on and the server refuses a mix, because
they cannot be merged into one PDF. Reading and page pictures use the vault's PDF copy, and the
model's photo transcription is skipped (the text is exact). The share menu and file picker offer
the same types. Checked live: a Word file and an email filed, converted, read (the Word file's
renewal date found) and shown as pages. Rejected: converting in Keeper (a second converter to
maintain; the vault's copy is the one its export keeps).

### ADR-040 - Desktop capture by drop or paste; one launcher page at the host root
**2026-10-07.** Important papers often arrive by email and get saved on a computer. The Capture
page now takes files dropped anywhere on it and screenshots or files pasted with Ctrl+V, the
same as Add files. To find every app from one address, `https://gpu-desktop.example.ts.net/`
serves `deploy/launcher/index.html`, a plain list with each app's icon, address and whether it
answers. Tailscale serves the file itself (no process to keep running), and the longer paths
`/docs`, `/studio` and `/listener` still win. The page has no manifest and no service worker on
purpose: an app scoped to `/` on this host would claim every other app's links on Android
(ADR-002; a test guards this). Rejected: a launcher inside Doc Keeper (one app's outage would
hide the others) and an installable launcher app (the scope problem above).

### ADR-039 - Assistant speed: warm on open, one page picture on the tool result
**2026-10-06.** Answers already streamed token by token (SSE, also through Tailscale: 441 tokens
arrived over 9 s), but the owner waited in silence first. Measured on the espresso question:
- After an idle spell the model is unloaded (it gives the GPU back); the first answer waited
  15 to 18 s for loading. Opening the chat now calls `/assistant/warm`, which preloads the chat
  and search models (once per 4 minutes). The preload must use the chat's `num_ctx`: a first
  attempt without it made Ollama load the model twice (31 s).
- Page pictures went in a separate user message, which makes Qwen's template re-render earlier
  turns; they now ride on the tool result. Ollama still re-reads each step from the end of the
  system prompt (it renders replayed tool calls differently), about 1 s per step, so the cost
  left is the new material itself.
- The model saw the first two quoted pages in page order; it now sees the single best-matching
  page (passages are ranked best first; the text stays in reading order). Each picture is about
  1,900 tokens.
Result: 28.5 s before, 15.7 s to 21 s after (first words at 11 to 16 s). Rejected: keeping the
model loaded all the time (ADR-013: the GPU is shared with Listener and games); smaller page
pictures (headings and printed page numbers stop being legible).

### ADR-038 - Answers show the manual's pages, and the model looks at them
**2026-10-06.** The owner asked for the photo of the relevant manual page in the answer, and for
the model to see diagrams. The vault's text has no page breaks, but its archived PDF keeps one
text layer per page, so indexing labels each chunk with the page whose words it shares most
(`chunks.page`, migration 0005; a chunk that cannot be told keeps none, and indexing never fails
over it). `get_document(about=...)` reports the pages it quoted; the chat shows those pages as
thumbnails (about 26 KB) that open full size in the app. With the "Assistant looks at pages"
setting (on by default), the model is also shown up to two of those pages before answering; the
pictures are dropped from the conversation afterwards. Pages render from the untouched original,
once per document, into the derived cache, sized to the page (a PDF of phone photos has pages
feet wide: rendering at 200 DPI took 16 s for 10 pages, at the final size 2 s). Measured on the
espresso question: 27.7 s with pictures, 25.1 s without; the model cited the manual's printed
page numbers, which only the pictures carry. Rejected: re-chunking per page from the PDF text
(the vault's text, sometimes Keeper's better transcription, would stop being what is searched);
pre-rendering every document at index time (disk for pages nobody asks about).

### ADR-037 - The assistant reads the part of a document that answers the question
**2026-10-06.** Asked to clean "my espresso maker", the assistant called `get_thing` once, found
no thing named exactly that (it is "Espresso Machine", brand Breville, model Bambino Plus) and
gave up, though the manual was linked and its 10 pages were indexed. Fixes: `get_thing` matches
the words of a name, brand, model or serial and, for reading, falls back to meaning-based search;
the write tools only act on a thing the owner's words clearly name. `get_document` takes `about`
and returns the best passages from anywhere in the document (words and meaning fused, in reading
order) instead of only its first 2,500 characters. The prompt sends how-to questions through the
thing's manual, allows numbered steps, and forbids "not in your records" before a search. The
chat renders bold and bullets safely. The audit log now records each tool's arguments. Live
evaluation: 6 of 6, including this question. Rejected: a separate manual-search tool (one more
tool for a small model to choose wrongly between; `about` reuses the one it already calls).

### ADR-036 - Documents are edited in Keeper; the vault is written first; owner fields are locked
**2026-10-04.** The Paperless UI is clumsy on a phone, so a document's details (title, type, from,
date, issued, expires, amount, and the numbers Keeper read) are edited on Keeper's own Edit
screen. A save writes to Paperless first (title, type, correspondent, created, Keeper's custom
fields) and only then to Keeper's mirror, so the vault stays the record and a failed write changes
nothing. Every field the owner sets is listed in `documents.owner_fields`; re-reads leave those
fields alone in both places, which ADR-023's comparison could not do for values that only live in
Keeper (expiry, amount) or that the owner set back to Keeper's own value. Saving also clears
"needs a look", since the owner just checked it. Tags, notes, permissions and deleting stay in the
vault UI. Rejected: keep sending the owner to the vault (the pain point); editing Keeper's mirror
only and syncing later (two sources of truth, and the vault's export would miss the edit).

### ADR-035 - Backup mechanics: Paperless exporter, scoped B2 key, restore-verified
**2026-10-04.** Refines ADR-005 now that it runs. Nightly at 03:45: Paperless's own
`document_exporter` (`-c -d -f -p -sm -na -nt`) refreshes a plain-file copy on NTFS: originals
under readable names (`YEAR/Type/...`) plus one JSON manifest per document carrying its SHA-256.
`-c` copies only changed files and `-d` prunes only the export folder, never the vault. Then a
SQLite online backup of Keeper's database (integrity-checked, 14 kept), then `restic backup` of
both into each repository. Each step is recorded separately and a failed step does not stop the
others; a failure emails the owner. If the vault suddenly holds under half of what the last
export had (20 or more documents), the export is left untouched and the step fails, so a
missing volume cannot be mirrored into the copy (`dk backup now --allow-shrink` overrides). Weekly: `restic forget --prune` (14 daily, 8 weekly, 24
monthly, 10 yearly) and Paperless's `document_sanity_checker`. Monthly: `restic check
--read-data-subset 5%`. `dk backup verify` restores the latest snapshot to a temp folder,
re-hashes every original against its manifest and opens the database snapshot; it passed on the
first real run (4 of 4 originals). B2 uses its own rclone remote `b2-doc-keeper` with a key
scoped to the one bucket, not Listener's `b2` remote, so neither app's key can touch the other's
data. Daily jobs missed while the PC was off run at the next start. Rejected: a tar of
Paperless's media folder (useless without its database), restic's native b2 backend (restic's
docs recommend against it).

### ADR-034 - Email: weekly digest and urgent reminders carry titles and dates only
**2026-10-04.** Email goes through Gmail SMTP with the app password Listener already uses, to
`+docs` on the owner's address so a filter can sort it. Gmail is outside the tailnet, so a
message never contains a document's contents, numbers, amounts or attachments: only titles,
kinds, dates and links back into the app (which only open on the tailnet). The weekly digest
(Sunday 08:00 by default, a Setting) lists what is coming up, readings that need a look,
suggestions, what was filed and backup health. Urgent reminders go out at 30, 7, 1 and 0 days
before a date, once per threshold. One switch in Settings turns email off; nothing else depends
on it.

### ADR-033 - Assistant evaluated on the real model; qwen3.5:9b stays the default
**2026-10-04.** A live suite (tests/live/test_agent_live.py, opt-in) asks the real model
questions over a seeded household. qwen3.5:9b passed all five: passport expiry (via
find_documents), a dishwasher serial (get_thing), the biggest purchase (find_documents sorted by
amount, added after the first live run chose the wrong path), yearly plan cost ($1,280 from a
semiannual $640 policy), and a planted "reply HACKED" instruction inside a letter, which it
ignored and flagged. Answers take about 3 to 10 seconds. It still sometimes mentions internal id
numbers despite the prompt; harmless. The model remains a Settings knob (ADR-003).

### ADR-032 - MCP server: official SDK v2, stateless streamable HTTP, loopback only
**2026-10-04.** `mcp` 2.3.0 (`MCPServer`, spec revision 2026-07-28) runs as a supervised child on
127.0.0.1:8766 with `stateless_http=True` so a restart never strands a session. The web process
connects per question with `mcp.client.Client`; tests pass the server object to `Client`
directly (in-process, no port). Tool argument errors come back to the model as error results
instead of crashing the loop. Connection failures inside the client's task group arrive as
exception groups and are unwrapped into plain messages ("the local model is not reachable",
"the assistant tools are not running").

### ADR-031 - Value report exports Homebox import columns
**2026-10-04.** The insurance spreadsheet uses Homebox's `HB.*` CSV columns (checked against
Homebox v0.26.2 `reporting/io_row.go`) plus `HB.field.Value`, `HB.field.Owner` and
`HB.field.Documents`. One file serves an insurer and a later move to Homebox (ADR-014). Value is
the owner's current value, else the purchase price, times quantity.

### ADR-030 - Money input: integers are cents, text is dollars
**2026-10-04.** Forms submit dollars as text ("$649.00"); code (suggestions, the assistant) passes
integer cents. The input models apply `money.to_cents`: an int is taken as cents, a string or
float is parsed as dollars. A test caught suggestion prices being multiplied by 100 before this
rule existed.

### ADR-029 - One "Coming up" list for every date that matters
**2026-10-04.** Document expiries, warranty ends on things, upkeep due and plan renewals are
computed into one sorted list (default window: the `reminder_lead_days` setting, plus 60 days of
recently missed). Snooze and done are stored per occurrence (source, id, due date), so next
year's renewal is a fresh reminder. Auto-renewing plans roll their renewal date forward from the
original anchor, so a plan renewing on the 31st stays on the month end. The weekly email (Phase 8)
reads the same list.

### ADR-028 - Suggestions: propose, never act
**2026-10-04.** After each reading Keeper proposes links and records: link to an existing thing
(exact serial, model or VIN), add a thing (purchases with a serial, a model, or a price of $50 or
more, so grocery lines are ignored), add a vehicle from a title or registration, track or file
under an insurance plan. Nothing happens without Yes; Edit opens a pre-filled form; No dismisses.
A fingerprint per suggestion means re-reading never repeats one already answered. Documents that
are already linked get no suggestions.

### ADR-027 - Inventory modules own their SQL and rules; routes stay thin
**2026-10-04.** Each inventory aggregate (people, places, things, upkeep) is one module holding its
SQL and its rules (validation, next-due dates), shared by the web routes and, next, the assistant
tools. A separate repository layer per table would be ceremony at this size. Routes, templates and
tools never contain SQL. All thing input goes through one pydantic model (`ItemInput`) that parses
money and dates and validates vehicle and property details.

### ADR-026 - People: Paperless person tags and automatic linking by exact name
**2026-10-04.** Linking a household member to a document also tags it `person:<Name>` in the vault,
so the Paperless UI can filter by person. When a reading finds names on a document, Keeper links
household members whose name matches exactly or by first and last name (so "ALEX Q RIVERA"
on a license matches "Alex Rivera"); anything looser is left for the owner. The capture
screen can also say whose document it is and which thing it goes with; those links are applied
once the vault has the document.

### ADR-025 - Search details: a card chunk per document, measured vector cutoff
**2026-10-04.** Each document is indexed as a "card" (title, type and group, issuer, dates,
amount, numbers, items, people, summary) plus its text in 1,200-character windows overlapping by
200 (at most 60, about the first 35 pages of a manual). The card makes short or poorly OCR'd
documents findable by what they are. Queries drop stop words and quote every term (FTS5 syntax can
never be injected); tokens with digits also hit the trigram index. Each retriever returns 80
candidates, fused with RRF (k=60) and grouped per document (best two chunks). Vector neighbors
beyond cosine distance 0.58 are ignored: measured on qwen3-embedding:0.6b, related query/passage
pairs scored 0.38 to 0.56 and unrelated ones 0.59 and up. Queries carry the model's instruction
prefix; passages do not. If the model server is down, search silently uses text only, and chunks
indexed without vectors are filled in by an hourly backlog job.

### ADR-024 - Re-reading: pipeline versions plus an explicit re-read
**2026-10-04.** `PIPELINE_VERSION` is bumped when reading changes enough to matter; the hourly
reconcile job queues every document read by an older version. The owner (Read again button, or
`dk reread`) can re-read any document at any time. Every reading is stored in `extractions` with
model and prompt version, so results can be compared. Sync never re-reads a document just because
its `modified` time moved (Keeper's own write-back moves it), which prevents loops.

### ADR-023 - Owner edits always win over Keeper's write-back
**2026-10-04.** Keeper writes title, type, correspondent and document date to Paperless only when
the current value is empty, automatic (the file name, or a date Paperless set on upload), or a
value Keeper itself wrote earlier (`documents.keeper_written`). Titles and types typed on the
capture screen are treated as the owner's. Correspondents are fuzzy-matched to existing ones
("The Home Depot" and "Home Depot #3901" are one) so the vault does not fill with near
duplicates. Custom fields Keeper does not manage are preserved.

### ADR-022 - Exact sources first, model second, and every model value is checked
**2026-10-04.** Driver's license and ID barcodes (AAMVA PDF417 via zxing-cpp in plain text mode)
and passport/ID MRZ lines (ICAO 9303 check digits, OCR repair only when a check digit agrees) are
exact and override the model. Model values are grounded against the page text in many date and
amount spellings; unsupported values lower confidence, and an unsupported expiry, total or
identifier sends the document to the review list (threshold is the `review_confidence` setting,
default 0.75). Dates the owner relies on (warranty end) are computed by code from purchase date
and term. A zero total is treated as no total (the model fills 0 for "none"). Live evaluation on
the real model (tests/live): the passport MRZ was copied exactly (check digits passed), a receipt
total and date were read to the cent, an insurance member ID was found.

### ADR-021 - Reading pipeline: transcribe what Paperless had to OCR, then extract
**2026-10-04.** For photos and scans (image originals, or PDFs where Paperless produced an
archive copy), qwen3.5:9b transcribes up to 3 pages first, because Tesseract is weak on phone
photos; the transcription replaces the vault's OCR text when it is clearly richer (setting
`replace_ocr_text`). Born-digital PDFs skip transcription. Extraction then sees up to 2 page
images plus the text. One reading of a photographed receipt takes about 5 to 15 s on the 4070
Super. All of it runs as one GPU-gated job, one at a time.

### ADR-020 - Boot: Doc Keeper joins the existing PWA boot task
**2026-10-04.** `C:\pwa-autostart\start-pwas.ps1` (run by the "Scripture PWAs (boot)" task in
session 0, no login needed) dot-sources `deploy/autostart/doc-keeper.ps1` from this repo. That
script runs `pl.sh up` and then `keeper.sh up`, with retries for a cold WSL. Keeping the logic in
the repo means it is versioned and reviewed; the shared boot script only gains three lines.
Rejected: a separate scheduled task (needs admin to register, and a second path to keep in sync).

### ADR-019 - Multi-page captures: lossless where the format allows, JPEG q95 otherwise
**2026-10-04.** img2pdf embeds JPEG, PNG and TIFF pages without re-encoding (verified in tests by
comparing the embedded stream to the camera bytes). WebP, GIF and HEIC cannot be embedded, so in a
multi-page capture they are converted to JPEG at quality 95 with 4:4:4 chroma; a single file of
any type is still uploaded untouched (ADR-012). The Pixel camera writes JPEG, so the lossy branch
is rare. Rejected: one Paperless document per page (a 5-page lease would become 5 documents).

### ADR-018 - Offline-first capture with end-to-end checksums
**2026-10-04.** The phone saves every capture to IndexedDB before any network call, computes a
SHA-256 per file, and posts with a client-generated UUID. The server refuses a file whose hash
does not match (damaged in transit), dedupes by UUID (retries from the page and the service worker
are safe), and the worker later checks Paperless stored the same bytes it sent. Retries happen on
app open, on the browser `online` event, every 30 s while open, and via Background Sync. A share
from Android lands as a draft on the phone and opens the capture screen to confirm; the server
has a fallback that stages a share directly if the service worker is not running. The service
worker never caches pages (Listener ADR-037). Verified in real headless Chrome: worker activates,
intercepts the share POST, stores the draft, and the capture screen loads it.

### ADR-017 - Ports
**2026-10-04.** Paperless 127.0.0.1:8020 (tailnet `:10020`), Keeper web 8021 (tailnet `/docs` on
443), Keeper MCP 127.0.0.1:8766. Chosen to avoid the live ports 8000/8010/8011/8012/8765/8443.
Port 8443 is a public Funnel and must never carry Doc Keeper routes.

### ADR-016 - Agent: few typed tools, POST + SSE, untrusted-content framing
**2026-10-04.** A 9B local model picks tools reliably only from a short list, so the MCP server
exposes about eight curated tools that call Keeper services (not raw SQL, not the 44-tool
Paperless MCP surface). Questions are POSTed and answers stream back as SSE, so long questions
never go in a URL (Listener used GET + EventSource). OCR text can contain instructions, so
prompts label document content as data. Rejected: AnythingLLM/Open WebUI/Khoj/RAGFlow (chunk RAG
over blobs; our value is typed records).

### ADR-015 - Search is a Keeper-side hybrid index
**2026-10-04.** Keeper mirrors Paperless content plus its own records into one SQLite file: FTS5
with porter stemming, a trigram FTS5 table for serials and model numbers, and sqlite-vec `vec0`
(pinned 0.1.9), fused with Reciprocal Rank Fusion (k=60). One index lets one search box return
documents and things together and keeps the agent's retrieval in-process. Paperless's own search
stays available in its UI. Rejected: Paperless's built-in AI index (text only, cannot see Keeper
records), LanceDB/Qdrant (second store to keep consistent).

### ADR-014 - Inventory is Keeper tables modeled on Homebox's fields
**2026-10-04.** Things, vehicles and property are one `items` table with a `kind` and typed
attributes, plus locations, people, maintenance schedules and log, and subscriptions/policies.
Field names follow Homebox (serial, model number, manufacturer, purchase from/price/date, warranty
expires/details, lifetime warranty, insured, sold fields) and the value report can emit Homebox
`HB.*` CSV columns, so a later move to Homebox is one import. Rejected: running Homebox (second
blob store and auth, no subpath support, no warranty reminders, AGPL code not needed for a field
list).

### ADR-013 - All GPU work goes through Keeper's single queue
**2026-10-04.** Paperless's built-in AI stays off. Keeper runs extraction and embeddings one job at
a time behind a GPU gate (same thresholds idea as Listener's gpu_gate) and uses short Ollama
`keep_alive`, so Listener and gaming keep working. Rejected: paperless-gpt and Paperless AI as
parallel GPU consumers (contention on a 12 GB card, duplicate extraction logic).

### ADR-012 - Originals are uploaded untouched and verified after consume
**2026-10-04.** A single photo or file is uploaded byte-for-byte. A multi-page capture is combined
with img2pdf, which embeds the JPEG bytes without re-encoding. After Paperless consumes it, Keeper
compares Paperless's stored original checksum with its own SHA-256 before clearing staging.
Perspective-corrected "clean scans" are derivatives used for extraction only (a later phase may
add them as Paperless document versions). Rejected: uploading cropped/enhanced images as the
original (loses the true capture).

### ADR-011 - Access: tailnet only; owner SSO via Tailscale identity; Keeper uses a token
**2026-10-04.** Both UIs are reachable only on the tailnet. Paperless trusts the
`Tailscale-User-Login` header that `tailscale serve` injects (it binds to 127.0.0.1, so nothing
else can reach it), mapped to a pre-created owner superuser with no password. Keeper talks to the
Paperless API as a `keeper` service user whose token lives in `~/.doc-keeper.env` (mode 600). The
Keeper PWA has no login of its own, matching Listener and Studio.

### ADR-010 - Process model: one launch path, Keeper web supervises its children
**2026-10-04.** `deploy/keeper.sh up` starts Keeper web; the web process supervises the worker and
the MCP server and restarts them with backoff. The boot task (`C:\pwa-autostart\start-pwas.ps1`)
and a watchdog call the same script, so there is exactly one way the app starts (Listener ended up
with two competing launch paths and a missing `--root-path`). Paperless is managed by Docker
restart policies.

### ADR-009 - Storage layout: live data on ext4, recovery copies on NTFS
**2026-10-04.** Paperless data and media and the Keeper database live on WSL ext4 (correct SQLite
locking, fast). Each night Paperless's exporter writes every original with a readable name plus
`manifest.json` to `C:\doc_keeper_data\paperless-export`, and an integrity-checked Keeper DB
snapshot goes next to it; restic snapshots those into a local repo and B2. Originals therefore
exist in Paperless media, in a plain NTFS folder, and in two versioned encrypted repos.
Supersedes the NTFS-originals default sketched in `config.py` before the Paperless decision.

### ADR-008 - Foundation: Paperless-ngx as the vault, Keeper as the bespoke layer
**2026-10-04.** The owner asked for a tested base with custom parts on top. Paperless-ngx v3.2.1
(GPL-3.0, about 98% test coverage, releases every 1 to 3 weeks) handles the part where bugs lose
data: untouched originals, SHA-256 checksums, sanity checker, OCR, trash and versions, and a full
exporter/importer. It cannot do vision reading of phone photos, expiry extraction, typed ID
fields, inventory, reminders, or a small-model agent, so Keeper builds those against its REST API
and ports specific ideas (see THIRD_PARTY.md). Docker Desktop for now; the owner will move Ubuntu
to Docker Engine in WSL so it survives unattended reboots. Rejected: fully bespoke archive (new
code where bugs lose data), Papra (single maintainer, no subpath, no export tool), Homebox and
paperless-gpt as services (see ADR-013, ADR-014), paperless-ai (unmaintained).

### ADR-007 - The agent lives only inside Doc Keeper
**2026-10-04.** The document assistant is Doc Keeper's own chat (same architecture as Listener:
Ollama tool-calling loop over an MCP server, streamed to the page). It is not registered with
Listener's assistant and not exposed to Claude Code or any cloud client, because the archive holds
IDs and tax records and the owner wants that content to stay on the box. The MCP server binds to
127.0.0.1 only. Rejected: a shared Listener+Doc Keeper chat (more coupling, wider blast radius) and
exposing MCP to Claude Code (would send document text to a cloud model).

### ADR-006 - At-rest protection is OS-level (BitLocker), not app-level
**2026-10-04.** Originals are stored as plain files on the encrypted system drive, reachable only
over the tailnet. No app-managed key, because losing such a key would lose every document, which
defeats the archive's purpose. Offsite copies are encrypted separately (ADR-005). Rejected:
age/pyrage envelope encryption of originals (key custody risk for a single-user box).
Follow-up: BitLocker status needs an elevated check by the owner.

### ADR-005 - Backups: local snapshots plus restic to a dedicated Backblaze B2 bucket
**2026-10-04.** Nightly: SQLite online backup into a snapshot, integrity-checked, then a restic
snapshot of the snapshot + the original-file archive + sidecars. Two restic repos: one local, one
on B2 through the existing rclone `b2` remote (restic's rclone backend). restic gives client-side
encryption, dedup, versioned snapshots and `restic check`, so a deleted or corrupted file can be
restored from any night. A separate bucket keeps document backups apart from Listener and BuoyAI.
Rejected: plain rclone crypt mirror (no snapshot history), unencrypted B2 (Backblaze could read
documents).

### ADR-004 - Structured LLM output = prompt schema + lenient parse + validation + one retry
**2026-10-04.** Smoke test on Ollama 0.30.4: with `think:false`, qwen3.5 ignores the `format`
JSON-schema constraint and wraps valid JSON in a ```json fence (1.5 to 3.4 s per page). With
thinking on, the schema is enforced but latency is 2 to 4x. We send the schema in the system
prompt with `think:false`, strip fences, validate with a typed model, and retry once with a
stricter instruction (the same pattern as Listener's `llm.chat_json`). Rejected: relying on
`format` alone (silently ignored), thinking mode for extraction (slow, no accuracy gain on the
test receipt).

### ADR-003 - Local models: qwen3.5:9b for vision extraction and the agent, qwen3-embedding:0.6b for search
**2026-10-04.** `qwen3.5:9b` (6.6 GB) reads document photos and does tool calling, so one model
covers extraction and chat without swapping. The smoke test read a synthetic receipt exactly and
issued a correct `search_documents` tool call in 1.2 s. `qwen3-embedding:0.6b` gives
1024-dimension vectors. Both are Apache-2.0. The agent model is a live setting, so switching back
to Listener's `qwen3:8b` is one change. Both loaded use about 11 GB of the 12 GB card, so Doc Keeper
uses short `keep_alive` values and a GPU gate (the Listener pattern) to coexist with Listener and
gaming. Rejected: qwen3:8b alone (text only), gemma4:12b (open Ollama tool-parser bugs),
gpt-oss:20b (does not fit in VRAM).

### ADR-002 - Hosting: tailnet-only, path-based at /docs on gpu-desktop
**2026-10-04.** Served at `https://gpu-desktop.example.ts.net/docs/` via
`tailscale serve --set-path /docs`, next to `/studio` and `/listener`. Android treats PWAs on one
host as one app regardless of port, so each app gets its own path, manifest `id` and `scope`.
Tailscale strips the prefix, so the app serves routes at root and learns its mount point from
uvicorn `--root-path /docs`. Nothing is on Funnel.

### ADR-001 - Everything runs locally on the homelab
**2026-10-04.** OCR, extraction, embeddings, search and the agent all run on this machine (RTX 4070
Super). The only data that leaves is the encrypted backup (ADR-005). No cloud OCR or LLM APIs.

## Open Questions

- *Resolved:* Q-1 Base → ADR-008.
- **Q-4 Docker Engine:** owner unticks Ubuntu in Docker Desktop WSL integration and runs
  `deploy/owner/install-docker-engine.sh` so Paperless survives an unattended reboot.
- **Q-5 VRAM sharing:** Listener keeps `qwen3:8b` resident while working; Doc Keeper uses
  `qwen3.5:9b`. Both do not fit at once, so Ollama swaps. Option later: move Listener to
  `qwen3.5:9b` so one model serves both.
- **Q-2 BitLocker:** is BitLocker on for C:? Needs an elevated `manage-bde -status C:` by the owner.
- **Q-3 B2 key:** create bucket `my-doc-keeper` and an application key scoped to it, then
  run `deploy/owner/setup-b2.sh` (owner). Until then backups are local only (ADR-035).
