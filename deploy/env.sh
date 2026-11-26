# Source me: shared environment for every Doc Keeper shell, script and launcher (WSL).
export DK_REPO="${DK_REPO:-/mnt/c/doc_keeper}"
# The venv lives on ext4: fast imports, and no clash with a Windows-side .venv in the repo.
export UV_PROJECT_ENVIRONMENT="${UV_PROJECT_ENVIRONMENT:-$HOME/.venvs/doc-keeper}"
export PATH="$HOME/.local/bin:$PATH"
