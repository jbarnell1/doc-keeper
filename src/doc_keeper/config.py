"""Runtime configuration.

Every knob has a safe default so the app boots with no env file. Machine-specific values and
secrets come from environment variables prefixed ``DK_`` or from ``~/.doc-keeper.env``.
Dashboard-tunable values live in the database instead (``doc_keeper.db.settings``); this module
holds only what must be known before the database opens. Storage layout: docs/ARCHITECTURE.md.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

_HOME = Path.home()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="DK_",
        env_file=_HOME / ".doc-keeper.env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Local state on ext4 (ADR-009).
    state_dir: Path = _HOME / ".local/share/doc-keeper"
    # Recovery copies on NTFS so they survive a WSL reset and are browsable from Windows.
    recovery_dir: Path = Path("/mnt/c/doc_keeper_data")

    # Keeper web (ADR-017). root_path is set by uvicorn --root-path, not here. The public URLs
    # are placeholders: the docs stack sets DK_PUBLIC_URL and DK_PAPERLESS_PUBLIC_URL from TAILNET.
    host: str = "127.0.0.1"
    port: int = 8021
    public_url: str = "https://gpu-desktop.example.ts.net/docs"

    # Paperless-ngx vault (ADR-008, ADR-011).
    paperless_url: str = "http://127.0.0.1:8020"
    paperless_public_url: str = "https://gpu-desktop.example.ts.net:10020"
    paperless_token: SecretStr = SecretStr("")
    paperless_compose_dir: Path = Path(__file__).resolve().parents[2] / "deploy/paperless"

    # Local AI (ADR-003, ADR-013). In production (lab) both point at gpu-desktop's GPU gateway
    # (ADR-046); with no status URL the gate reads the local nvidia-smi.
    ollama_url: str = "http://127.0.0.1:11434"
    gpu_status_url: str = ""
    vision_model: str = "qwen3.5:9b"
    embed_model: str = "qwen3-embedding:0.6b"
    embed_dims: int = 1024
    mcp_port: int = 8766
    # Loopback; 0.0.0.0 in the container, where only the chat stack can reach it (ADR-046).
    mcp_host: str = "127.0.0.1"

    upload_max_bytes: int = 60 * 1024 * 1024

    # Backups (ADR-005). The B2 repository is optional until the owner creates bucket + key.
    restic_binary: str = str(_HOME / ".local/bin/restic")
    restic_password_file: Path = _HOME / ".config/doc-keeper/restic-password"
    restic_b2_repo: str = ""  # e.g. "rclone:b2-doc-keeper:my-doc-keeper/restic"

    # Email (ADR-034): Gmail SMTP with an app password, the same account Listener uses.
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: SecretStr = SecretStr("")
    mail_to: str = ""

    @property
    def db_path(self) -> Path:
        return self.state_dir / "keeper.db"

    @property
    def staging_dir(self) -> Path:
        return self.state_dir / "staging"

    @property
    def derived_dir(self) -> Path:
        return self.state_dir / "derived"

    @property
    def paperless_export_dir(self) -> Path:
        return self.recovery_dir / "paperless-export"

    @property
    def db_snapshot_dir(self) -> Path:
        return self.recovery_dir / "keeper-db"

    @property
    def restic_local_repo(self) -> Path:
        return self.recovery_dir / "restic-local"


@lru_cache
def get_settings() -> Settings:
    return Settings()
