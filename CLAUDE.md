# CLAUDE.md: Doc Keeper harness

Read this first every session. It points to the canonical docs and the rules that keep the code
and docs from drifting.

## What this is
Private document archive + home inventory for one household, fully local on the homelab
(Windows 11 + WSL2 Ubuntu, RTX 4070 Super). Paperless-ngx is the vault; Keeper (this repo) is the
phone PWA, extraction pipeline, inventory, search, agent and backups. Repo: `jbarnell1/doc-keeper`
(private).

## Canonical documents (link to these, never duplicate them)
| Topic | Source of truth |
|---|---|
| Why we chose X | `docs/DECISIONS.md` (ADRs, newest first) |
| System design, data flow, storage layout, ports | `docs/ARCHITECTURE.md` |
| What is built, what is next | `docs/ROADMAP.md` |
| How to run, restart, back up, restore | `docs/RUNBOOK.md` |
| Code borrowed or adapted from other projects | `docs/THIRD_PARTY.md` |

## Working agreement
1. **Decisions go through the `log-decision` skill**: new ADR at the top of DECISIONS.md, close
   the open question, propagate to other docs as links (`see ADR-0NN`).
2. **One PR per feature slice**, branch `pr/<slug>`, squash-merged by Claude after CI passes and
   the change is verified on the box. The owner does not review code; tests and verification are
   the review. Never push straight to `main` except the initial bootstrap.
3. **Layering:** web routes and MCP tools call service functions; SQL lives only in the owning
   package's repository or domain modules (ADR-027), never in routes, templates or tools;
   every external system (Paperless, Ollama, restic, SMTP, Tailscale) sits behind one client
   class with a fake for tests. No business logic in templates or route handlers.
4. **Tests ship with the code.** Unit tests run with fakes and no network. Tests that need live
   Paperless/Ollama are marked and opt-in (`DK_LIVE_TESTS=1`).
5. **Originals are sacred.** Keeper never modifies or deletes a Paperless original. Any feature
   that would needs an ADR first.
6. **Prose style:** no em dashes in docs, PRs, commits or UI copy (owner preference). Plain,
   specific language.

## Hard constraints
- Everything runs locally; the only outbound data is restic-encrypted backups (ADR-001, ADR-005).
- Tailnet only. Port 8443 is a public Funnel for another project: never route Doc Keeper there.
- Path-based hosting at `/docs` on `https://docs.example.ts.net` (Tailscale strips the prefix;
  uvicorn `--root-path /docs`). Every in-app URL must be prefixed with `{{ base }}` /
  `request.scope["root_path"]` (ADR-002, ADR-046).
- Share the 12 GB GPU: GPU jobs go through the gate and use short `keep_alive` (ADR-013). In
  production the GPU is gpu-desktop's, reached through its GPU gateway (ADR-046).
- Production runs on lab, the Linux homelab server, in `/srv/stacks/docs` (ADR-046, ADR-047): Keeper, Paperless and their
  Tailscale sidecars, no host ports. Inside the stack Keeper still uses 8021 and MCP 8766.

## Environment
- Deploy: commit, then `deploy/stack/deploy.sh` (Git Bash in a Claude worktree, else WSL). It
  rebuilds the Keeper container on lab and runs the stack's check (ADR-046, ADR-047).
- Development and tests run in WSL Ubuntu on gpu-desktop from `/mnt/c/doc_keeper`;
  `source deploy/env.sh` first (venv on ext4
  at `~/.venvs/doc-keeper`, managed by uv, Python 3.12).
- From Windows: `wsl -d Ubuntu -e bash -lc 'cd /mnt/c/doc_keeper && source deploy/env.sh &&
  uv run pytest'`. Use `-e`: plain `wsl --` runs an outer shell that expands `$VARS` too early.
- `tailscale serve` changes need an elevated shell on this box; put them in
  `deploy/owner/tailscale-serve.ps1` for the owner.
- Ollama 0.40.x runs as a systemd service in WSL, shared with Listener and Open WebUI (ADR-042);
  WSL is capped at 16 GB and idle models unload after 2 minutes (ADR-045).
- Secrets live in `~/.doc-keeper.env` (WSL, mode 600). Never commit or print them.
