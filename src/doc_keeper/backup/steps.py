"""Backup building blocks (ADR-005, ADR-009). Each step is a small function that does one thing.

External programs (Paperless's exporter via pl.sh, restic) run through a ``Runner`` so tests can
substitute fakes. Nothing here deletes an original: the exporter's ``-d`` only prunes its own copy
folder, and restic keeps history (snapshots) of everything it has seen.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from doc_keeper.clock import utcnow

Runner = Callable[..., subprocess.CompletedProcess[str]]

EXPORT_ARGS = ("../export", "-c", "-d", "-f", "-p", "-sm", "-na", "-nt", "--no-progress-bar")
KEEP_SNAPSHOTS = 14
SHRINK_MIN = 20  # below this many exported documents, a drop is ordinary housekeeping
RETENTION = (
    "--keep-daily",
    "14",
    "--keep-weekly",
    "8",
    "--keep-monthly",
    "24",
    "--keep-yearly",
    "10",
)


class StepFailed(Exception):
    pass


def default_runner(
    argv: Sequence[str], *, timeout: float, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(argv), capture_output=True, text=True, timeout=timeout, env=env, check=False
    )


def _ok(result: subprocess.CompletedProcess[str], what: str) -> str:
    if result.returncode != 0:
        tail = (result.stderr or result.stdout or "").strip().splitlines()[-3:]
        raise StepFailed(f"{what} failed (exit {result.returncode}): {' | '.join(tail)}"[:500])
    return result.stdout


# -- Paperless export -------------------------------------------------------------------------


def export_paperless(pl_sh: Path, export_dir: Path, run: Runner = default_runner) -> str:
    """Refresh the plain-file export: originals with readable names + per-document manifests."""
    _ok(
        run([str(pl_sh), "manage", "document_exporter", *EXPORT_ARGS], timeout=3600),
        "Paperless export",
    )
    originals = export_dir / "originals"
    count = sum(1 for p in originals.rglob("*") if p.is_file()) if originals.exists() else 0
    return f"{count} originals exported"


def exported_count(export_dir: Path) -> int:
    """Documents in the current export (one split manifest per document)."""
    return sum(1 for _ in export_dir.glob("json/**/*-manifest.json")) if export_dir.exists() else 0


def guard_shrink(vault_count: int, exported: int) -> None:
    """Refuse to refresh the export when the vault looks emptied (a missing volume after a Docker
    change, say): the exporter's ``-d`` would mirror the loss into the copy. Older nights stay in
    restic either way; this keeps the plain copy on NTFS intact too."""
    if exported >= SHRINK_MIN and vault_count < exported // 2:
        raise StepFailed(
            f"the vault has {vault_count} documents but the last export had {exported}, so the "
            "export was left as it was. If that drop is expected: dk backup now --allow-shrink"
        )


# -- Keeper database snapshot ------------------------------------------------------------------


def snapshot_db(db_path: Path, dest_dir: Path, keep: int = KEEP_SNAPSHOTS) -> Path:
    """Consistent copy of the live database (SQLite online backup), checked, old copies pruned."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / f"keeper-{utcnow():%Y%m%d-%H%M%S}.db"
    source = sqlite3.connect(db_path)
    copy = sqlite3.connect(target)
    try:
        source.backup(copy)
        verdict = copy.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        copy.close()
        source.close()
    if verdict != "ok":
        target.unlink(missing_ok=True)
        raise StepFailed(f"database snapshot failed its integrity check: {verdict}")
    for old in sorted(dest_dir.glob("keeper-*.db"))[:-keep]:
        old.unlink()
    return target


# -- restic -------------------------------------------------------------------------------------


def ensure_password(path: Path) -> Path:
    """restic's repository password, generated once. Losing it makes the backups unreadable,
    so the owner keeps a copy in a password manager (RUNBOOK)."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(mode=0o600)
        path.write_text(secrets.token_urlsafe(32) + "\n")
    path.chmod(0o600)
    return path


@dataclass(frozen=True)
class Restic:
    binary: str
    password_file: Path
    run: Runner = default_runner

    def _do(self, repo: str, *args: str, timeout: float = 7200) -> str:
        argv = [self.binary, "-r", repo, "--password-file", str(self.password_file), *args]
        return _ok(self.run(argv, timeout=timeout), f"restic {args[0]} ({repo})")

    def ensure_repo(self, repo: str) -> bool:
        """Initialize the repository if it does not exist yet. True if created now."""
        probe = self.run(
            [self.binary, "-r", repo, "--password-file", str(self.password_file), "cat", "config"],
            timeout=120,
        )
        if probe.returncode == 0:
            return False
        self._do(repo, "init", timeout=300)
        return True

    def backup(self, repo: str, paths: Sequence[Path], tag: str = "nightly") -> str:
        out = self._do(repo, "backup", "--json", "--tag", tag, *[str(p) for p in paths])
        summary = next(
            (
                json.loads(line)
                for line in reversed(out.splitlines())
                if '"message_type":"summary"' in line.replace(" ", "")
            ),
            {},
        )
        return (
            f"snapshot {summary.get('snapshot_id', '?')[:8]}: "
            f"{summary.get('files_new', 0)} new files, "
            f"{summary.get('data_added', 0) / 1e6:.1f} MB added"
        )

    def forget_prune(self, repo: str) -> str:
        self._do(repo, "forget", "--prune", *RETENTION)
        return "old snapshots pruned"

    def check(self, repo: str, subset: str = "5%") -> str:
        self._do(repo, "check", "--read-data-subset", subset)
        return f"repository checked ({subset} of data read back)"

    def restore_latest(self, repo: str, target: Path) -> Path:
        self._do(repo, "restore", "latest", "--target", str(target))
        return target


# -- restore verification -------------------------------------------------------------------------


@dataclass(frozen=True)
class Verification:
    checked: int
    missing: list[str]
    mismatched: list[str]

    @property
    def ok(self) -> bool:
        return self.checked > 0 and not self.missing and not self.mismatched


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_export(export_root: Path) -> Verification:
    """Every original in a (restored) export matches the checksum in its manifest."""
    checked, missing, mismatched = 0, [], []
    for manifest in sorted(export_root.glob("json/**/*-manifest.json")):
        for entry in json.loads(manifest.read_text()):
            if entry.get("model") != "documents.document":
                continue
            name = entry.get("__exported_file_name__")
            expected = (entry.get("fields") or {}).get("checksum")
            if not name or not expected:
                continue
            checked += 1
            original = export_root / name
            if not original.exists():
                missing.append(name)
            elif _sha256(original) != expected:
                mismatched.append(name)
    return Verification(checked, missing, mismatched)


def verify_db_snapshot(root: Path) -> str:
    """The newest Keeper database snapshot under a (restored) tree opens and passes its check."""
    snapshots = sorted(root.rglob("keeper-*.db"), key=lambda p: p.name)
    if not snapshots:
        raise StepFailed("no Keeper database snapshot found")
    copy = sqlite3.connect(f"file:{snapshots[-1]}?mode=ro", uri=True)
    try:
        verdict = copy.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        copy.close()
    if verdict != "ok":
        raise StepFailed(f"{snapshots[-1].name} failed its integrity check: {verdict}")
    return snapshots[-1].name
