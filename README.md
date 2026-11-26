# Doc Keeper

A private archive for the household's important documents and a record of the things we own,
running entirely on the homelab.

- **Phone app:** `https://docs.<tailnet>.ts.net/docs/` (tailnet only, installable PWA)
- **Vault UI (desktop):** `https://paperless.<tailnet>.ts.net` (Paperless-ngx)
- **How it works:** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- **Why it works that way:** [docs/DECISIONS.md](docs/DECISIONS.md)
- **Operating it:** [docs/RUNBOOK.md](docs/RUNBOOK.md)
- **What is next:** [docs/ROADMAP.md](docs/ROADMAP.md)

## Development

Everything runs inside WSL Ubuntu from `/mnt/c/doc_keeper`. The virtualenv lives on ext4 at
`~/.venvs/doc-keeper` (set by `deploy/env.sh`), not in the repo.

```bash
cd /mnt/c/doc_keeper && source deploy/env.sh
uv sync                 # install dependencies
uv run pytest           # unit tests (no Paperless or Ollama needed)
uv run ruff check . && uv run ruff format --check .
uv run dk migrate       # create or upgrade the database
```

Tests marked `ollama` or `paperless` need the live services and are skipped unless
`DK_LIVE_TESTS=1`.

## How it was built

Built with heavy help from Claude Code and tested with pytest (unit tests run against fakes, with
no network).

## License

GNU Affero General Public License v3.0 (AGPL-3.0). See [LICENSE](LICENSE).
