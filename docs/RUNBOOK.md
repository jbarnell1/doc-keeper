# Runbook

How to operate Doc Keeper. Sections are added as each phase lands (see ROADMAP.md).

Run WSL commands from Windows with `wsl -d Ubuntu -e bash -lc '...'`. Use `-e`: without it,
`wsl.exe` runs the line through an outer shell first and expands `$VARS` too early.

## Production: the docs stack on lab (ADR-046, ADR-047)

Keeper and Paperless run as containers in `/srv/stacks/docs` on lab, the Ubuntu homelab server.
Open a shell there with `ssh $DK_DEPLOY_HOST` (from Windows' OpenSSH; the
`user@server` that `deploy/stack/deploy.sh` reads from `deploy/stack/deploy.local.sh`), then
`cd /srv/stacks/docs` and use `sudo` for docker.

| Task | Command |
|---|---|
| Deploy committed code | on gpu-desktop: `deploy/stack/deploy.sh` (Git Bash in a Claude worktree, else WSL) |
| Status | `docker compose ps`; `./check.sh` passes when Keeper, Paperless and the GPU all answer |
| Restart Keeper | `docker compose restart keeper` |
| Logs | `docker compose logs -f keeper`; job logs in `data/keeper/logs/` |
| A `dk` command | `docker compose exec keeper python -m doc_keeper.cli jobs` (any command from the list below) |
| Paperless management | `docker compose exec webserver python3 manage.py document_sanity_checker` |
| Stop everything | `docker compose stop` (Docker starts it again at boot unless stopped) |

- **Addresses:** Keeper `https://docs.example.ts.net/docs/`, Paperless
  `https://paperless.example.ts.net`. The old gpu-desktop addresses redirect there for now.
- **AI:** jobs go to gpu-desktop's GPU gateway. When gpu-desktop is off, reading waits in the
  queue (Status shows "GPU unreadable; waiting") and resumes on its own.
- **Moving to another machine:** `/srv/stacks/_tools/move-stack.sh docs <target>`, then change only
  `.env` there (README in `/srv/stacks`).
- The commands and paths in the sections below describe development on gpu-desktop; in production
  the same `dk` commands run through `docker compose exec keeper`.

## Everyday commands (WSL)

```bash
cd /mnt/c/doc_keeper && source deploy/env.sh
uv run dk migrate          # apply database migrations
uv run dk jobs             # job queue counts by status
uv run dk paths            # where data, backups and snapshots live
uv run dk vault check      # can Keeper reach Paperless with its token
uv run dk vault bootstrap  # (re)create Keeper's document types, tags, custom fields
uv run dk vault resync     # re-copy every document's vault fields into Keeper
uv run dk backup now       # back up immediately; `dk backup verify` proves a restore
uv run dk email test       # check email works
```

## Where things live
See the storage table in [ARCHITECTURE.md](ARCHITECTURE.md#storage-layout-adr-009).

## Vault (Paperless-ngx)

All through `deploy/paperless/pl.sh` (WSL):

| Task | Command |
|---|---|
| Start / stop / status | `pl.sh up`, `pl.sh down`, `pl.sh ps` |
| Logs | `pl.sh logs` |
| Management command | `pl.sh manage document_sanity_checker` |
| First-time setup | `pl.sh init` then `pl.sh users <tailnet-login>` then `dk vault bootstrap` |

- **Sign-in:** open `https://paperless.example.ts.net` from any tailnet device; you are
  signed in as your tailnet identity (no password exists for the owner account). See ADR-011.
- **Keeper's API token** lives in `~/.doc-keeper.env` as `DK_PAPERLESS_TOKEN` (mode 600).
  To rotate it, delete the token in the Paperless admin (Auth Token), re-run
  `pl.sh users <login>`, then restart Keeper.
- **Secret key** lives in `~/.config/doc-keeper/paperless.secrets.env` (mode 600). Losing it
  invalidates sessions only; documents are unaffected.
- **Data:** `~/doc-keeper-data/paperless/{data,media,consume,valkey}` on WSL ext4.

### Upgrading Paperless
1. Run a backup first: `uv run dk backup now`.
2. Read the release notes for every version between the pinned tag and the target.
3. Change the image tag in `deploy/paperless/docker-compose.yml`, then `pl.sh pull && pl.sh up`.
4. `uv run dk vault check` and open the vault UI.
5. Commit the tag change in its own PR with the release-notes summary.

## Owner one-time setup

| Step | How | Status |
|---|---|---|
| Publish `/docs`, `:10020` and the launcher at `/` on the tailnet | Elevated PowerShell: `deploy/owner/tailscale-serve.ps1` (re-run after 2026-10-07 for the launcher) | launcher pending |
| Boot-safe Docker for the vault | Untick Ubuntu in Docker Desktop WSL integration, then `sudo bash deploy/owner/install-docker-engine.sh` in WSL | pending |
| Backblaze bucket + key | Console, then `deploy/owner/setup-b2.sh` in WSL (see Backups) | pending |
| Restic password in a password manager | See Backups | pending |
| BitLocker check | Elevated: `manage-bde -status C:` | pending |
| Watchdog (optional) | Elevated: `deploy/owner/install-watchdog.ps1` | optional |

## Keeper (web + worker)

`deploy/keeper.sh` is the only way Keeper starts (ADR-010). In WSL:

| Task | Command |
|---|---|
| Start (no-op if healthy) | `keeper.sh up` |
| Restart after a code change | `keeper.sh restart` |
| Stop | `keeper.sh down` |
| Health and pids | `keeper.sh status` |
| Logs | `keeper.sh logs` (files in `~/.local/share/doc-keeper/logs/`) |
| Restart only if unhealthy | `keeper.sh watchdog` |

- **Boot:** the "Scripture PWAs (boot)" task runs `C:\pwa-autostart\start-pwas.ps1`, which
  dot-sources `deploy/autostart/doc-keeper.ps1` (ADR-020). Its log is
  `C:\pwa-autostart\last-run.log`.
- **Status page:** `/docs/status` shows the vault, worker heartbeat, job counts and failed jobs.
- **A capture says "Needs attention":** open Status for the job error. Fix the cause, then tap
  Retry on the home screen. Staged files are kept until the vault holds a verified copy.
- **Local UI testing without Tailscale:** run a second instance without the prefix that shares the
  database: `DK_NO_CHILDREN=1 uvicorn doc_keeper.web.app:create_app --factory --port 8031`.
  Service workers need a real browser (the Claude desktop browser pane refuses them).

### Reading documents
- Keeper reads every new document automatically (sync every 2 minutes, then one GPU job at a time).
  It waits while the GPU is busy (games, Listener); see Status for "waiting for GPU".
- **Needs a look** on the home screen lists readings Keeper was unsure about. Open one, compare
  with the document, then tap **Looks right**, or **Edit** to correct it (saved to the vault too,
  and Keeper never overwrites what you set; see ADR-036). **Read again** re-reads the rest.
- Re-read from the command line: `uv run dk reread 12 15` or `uv run dk reread --all`.
- Measure reading quality on the real model: `DK_LIVE_TESTS=1 uv run pytest tests/live -s`.

### Search index
- Rebuilt automatically when a document's text changes. Force it with `uv run dk reindex 12` or
  `uv run dk reindex --all` (for example after changing the embedding model, or to add page
  numbers to documents indexed before ADR-038).
- Search works without the model server (text only); vectors catch up hourly.

### Assistant
- Ask (`/docs/ask`, the spark button) answers with the models on gpu-desktop through the GPU
  gateway (ADR-048). If it says the 4070 is not answering, check
  `https://gpu-desktop.example.ts.net:10434/gpu` from lab and
  `systemctl status gpu-gateway ollama` on gpu-desktop.
- Models are Settings > AI knobs: Ask quick, deep and router models. Conversations are deleted
  90 days after their last message (`ask_purge`, daily 04:10).
- The household chat is still Open WebUI (`https://chat.example.ts.net/`, ADR-043).
- Open WebUI reaches Keeper's tools at `http://doc-keeper:8766/mcp` over lab's `apps`
  Docker network (the "Doc Keeper" tool server, ADR-046). If the tools stop answering,
  `docker compose restart keeper` in the docs stack.
- Page pictures (`/docs/d/<id>/page/<n>`, and the sharp copies the full-screen viewer asks
  for when zoomed in) are cached in `~/.local/share/doc-keeper/derived/pages/` and can be
  deleted any time (ADR-038, ADR-049).
- The old `agent_log` table (questions and answers from Keeper's former chat) is kept but no
  longer written.

### Email and Office files
- Attachments: in Gmail on the phone, open the attachment, Share, Doc Keeper. PDFs, photos, Word,
  Excel, PowerPoint, OpenDocument and RTF files are accepted; each Office file or email is kept
  as its own document (ADR-041).
- An email with no attachment: on a computer, Gmail's three-dot menu, Download message (`.eml`),
  then drop it on Capture. On the phone: three-dot menu, Print, Save as PDF, then share the PDF.
- The vault converts these with its Tika and Gotenberg containers (`pl.sh ps` lists them). If a
  Word file stays "Needs attention", check `pl.sh logs` for a conversion error.

### On a computer
- Open `https://docs.example.ts.net/docs/` with Tailscale running. On Capture, drop
  files anywhere on the page or paste a screenshot (Ctrl+V). Chrome or Edge can install it as an
  app from the address bar.
- `https://gpu-desktop.example.ts.net/` lists every homelab app (ADR-040).

### Installing the phone app
1. Send any captures still waiting on the phone, then uninstall an app installed from the old
   gpu-desktop address.
2. On the Pixel with Tailscale on, open `https://docs.example.ts.net/docs/` in Chrome.
3. Menu > Add to Home screen > Install. "Doc Keeper" then appears in Android's Share menu.

**Another app opens, or Chrome says "already installed":** some app on this host claims `/`.
Android ignores the port when it matches a link to an installed app, so every app on
gpu-desktop must keep its manifest scope to its own path, whatever port it uses: Doc Keeper
`/docs/`, Studio `/studio/`, Night Shift `:10012/nightshift/`, Clip Studio `:10011/clips/`
(see ADR-002). Check an app with `curl -s <its address>/manifest.webmanifest`, narrow the scope in
that app, then uninstall and reinstall it on the phone.

## Backups and recovery

What runs by itself (ADR-035), with results on `/docs/status` and in the weekly email:

| When | What |
|---|---|
| 03:45 daily | Paperless export, Keeper database snapshot, restic to lab's HDD (`/mnt/f/doc-keeper/restic-local`) and B2 |
| 04:15 daily | gpu-desktop copies the new snapshots from lab into `C:\doc_keeper_data\restic-local` (ADR-044, ADR-046); log in `C:\pwa-autostart\backup\doc-keeper-copy.log` |
| 04:30 Sunday | Prune old snapshots, Paperless integrity check |
| every 30 days | restic reads back 5% of the stored data |

A failed nightly step emails you. Missed runs (PC off at 03:45) run at the next start.

```bash
uv run dk backup now                      # back up immediately (before upgrades, after a big import)
uv run dk backup verify                   # restore the latest snapshot to /tmp and re-hash everything
uv run dk backup verify --repo "Backblaze B2"
```

### The restic password: keep a copy outside this PC
`~/.config/doc-keeper/restic-password` (WSL, mode 600) unlocks the local, lab and B2
repositories (and the homelab's own gpu-desktop backup). If this PC dies and that file is gone, the backups cannot be read by anyone,
including you. Copy its contents into your password manager now:
`wsl -d Ubuntu -e cat ~/.config/doc-keeper/restic-password`. Re-check yearly.

### Setting up the B2 copy (once)
1. Backblaze console: create a private bucket `my-doc-keeper` with Default Encryption on and
   lifecycle "keep prior versions for 30 days".
2. App Keys: add a key with access to that bucket only, Read and Write.
3. WSL: `bash /mnt/c/doc_keeper/deploy/owner/setup-b2.sh` and paste the keyID and key when asked.
   It stores the key in rclone's config (never printed), runs a first backup and a verify, and
   restarts Keeper. Re-run it to rotate the key.

### Get one file back
Most of the time the vault still has it: search in Doc Keeper, or open the vault. If a file was
deleted or damaged, its export copy is in `C:\doc_keeper_data\paperless-export\originals\`
(readable names, `YEAR/Type/...`). For an older version, from WSL:

```bash
R="$HOME/.local/bin/restic -r /mnt/c/doc_keeper_data/restic-local --password-file $HOME/.config/doc-keeper/restic-password"
$R snapshots                                   # one per night
$R find "*passport*"                           # which snapshots hold it
$R restore <snapshot-id> --target /tmp/dk-restore --include "/mnt/c/doc_keeper_data/paperless-export/originals/2026/Identity"
```
For B2 use `-r rclone:b2-doc-keeper:my-doc-keeper/restic` instead. If this PC's drive is
gone, use lab's repository (ADR-044, ADR-047):
`-r sftp:<user>@<server-ip>:/mnt/f/doc-keeper/restic-local -o "sftp.command=/mnt/c/Windows/System32/OpenSSH/ssh.exe <user>@<server-ip> -s sftp"`.

### Rebuild after losing the PC (restore drill)
Practise this once a year on a spare folder; it is how "recover any document" is proven.
1. New machine: WSL Ubuntu, Docker, this repo, restic and rclone. Put the restic password back in
   `~/.config/doc-keeper/restic-password`. For B2 create the remote by hand with
   `rclone config create b2-doc-keeper b2 account <keyID> key <applicationKey>` and add the
   `DK_RESTIC_B2_REPO` line. Do not run `setup-b2.sh` or let Keeper start yet: both back up
   right away, and an empty machine would become the "latest" snapshot (use `$R snapshots` and a
   snapshot id instead of `latest` if that happens).
2. `uv run dk backup verify` (add `--repo "Backblaze B2"` for the offsite copy) proves the latest
   snapshot is whole. Then `$R restore latest --target /` puts `paperless-export/` and
   `keeper-db/` back under `/mnt/c/doc_keeper_data/`.
3. Vault: `pl.sh init` (a fresh, empty Paperless; do not add users yet), then
   `pl.sh manage document_importer ../export` (the export folder is mounted there),
   `pl.sh users <tailnet-login>` for a new Keeper token, then
   `pl.sh manage document_thumbnails`, `pl.sh manage document_archiver` and
   `pl.sh manage document_index reindex` (the export skips thumbnails and searchable copies, which
   are rebuilt from the originals). Document ids are preserved, so Keeper's links still match.
4. Keeper: copy the newest `keeper-db/keeper-*.db` to `~/.local/share/doc-keeper/keeper.db`, put
   back the SMTP and B2 lines in `~/.doc-keeper.env`, `uv run dk migrate`,
   `keeper.sh up`. Things, plans, people and upkeep history live only in this database; readings
   and the search index can also be rebuilt with `dk reread --all`.

### If only one side is damaged
- **Keeper database lost or corrupt, vault fine:** `keeper.sh down`, copy the newest snapshot from
  `C:\doc_keeper_data\keeper-db\` over `keeper.db` (remove `keeper.db-wal` and `keeper.db-shm`),
  `keeper.sh up`. Documents filed after that snapshot are picked up by the next sync; run
  `dk reread` for them if their readings are missing.
- **Vault damaged, export fine:** step 3 above.

## Email

- Gmail SMTP with Listener's app password, sent to `+docs` on your address (ADR-034). Settings in
  `~/.doc-keeper.env`: `DK_SMTP_USER`, `DK_SMTP_PASSWORD`, `DK_MAIL_TO`.
- `uv run dk email test` or Settings > Send a test email; `uv run dk email digest` sends this
  week's digest now. Turn email off in Settings > Reminders.
- Messages carry titles, kinds and dates only, never document contents or numbers.

## Watchdog (optional)
`deploy/owner/install-watchdog.ps1` (elevated) registers a task that runs `keeper.sh watchdog`
every 5 minutes: it restarts Keeper only when the health check fails and logs to
`~/.local/share/doc-keeper/logs/watchdog.log`.
