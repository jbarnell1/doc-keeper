"""Receive a capture from the phone and stage it safely before the vault sees it.

Guarantees:
- Idempotent per ``client_id`` (the phone retries freely; a repeat returns the first capture).
- Files are checked by content, not by the declared type, and against the SHA-256 the phone
  computed, so a truncated or corrupted upload is refused instead of archived.
- Files and rows appear together: files are written to a private temp folder first and moved
  into place inside the same transaction that records them.
"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from doc_keeper import filetypes
from doc_keeper.capture import repo
from doc_keeper.capture.repo import CaptureFile
from doc_keeper.db.connection import transaction
from doc_keeper.jobs import queue

SOURCES = ("camera", "share", "upload")
MAX_FILES = 50
_CHUNK = 1 << 16


class CaptureRejected(Exception):
    """The upload is not acceptable; the message is shown to the owner."""


@dataclass(frozen=True)
class IncomingFile:
    filename: str | None
    stream: BinaryIO
    claimed_sha256: str | None = None


@dataclass(frozen=True)
class StageResult:
    capture_id: int
    client_id: str
    status: str
    created: bool


def _write(incoming: IncomingFile, dest_dir: Path, seq: int, max_bytes: int) -> CaptureFile:
    """Write one upload, then decide by its bytes what it is (an Office file is a zip, so the
    whole file is needed). Refuses empty, oversized, unknown and damaged files."""
    name = incoming.filename or "file"
    digest = hashlib.sha256()
    raw = dest_dir / f"{seq:03d}.incoming"
    size = 0
    with raw.open("xb") as out:
        while chunk := incoming.stream.read(_CHUNK):
            size += len(chunk)
            if size > max_bytes:
                raise CaptureRejected(f"{name} is larger than {max_bytes // (1024 * 1024)} MB")
            digest.update(chunk)
            out.write(chunk)
    if not size:
        raise CaptureRejected(f"{name} is empty")
    kind = filetypes.identify(raw, incoming.filename)
    if kind is None:
        raise CaptureRejected(
            f"{name} is not a photo, PDF, Office file or email Keeper can archive"
        )
    sha = digest.hexdigest()
    if incoming.claimed_sha256 and incoming.claimed_sha256.lower() != sha:
        raise CaptureRejected(f"{name} arrived damaged (checksum mismatch); it will be resent")
    path = raw.rename(dest_dir / f"{seq:03d}{kind.ext}")
    return CaptureFile(seq, path, kind.mime, size, sha, incoming.filename)


def stage_capture(
    conn: sqlite3.Connection,
    staging_root: Path,
    *,
    client_id: str,
    source: str,
    hints: dict[str, Any],
    files: Sequence[IncomingFile],
    max_bytes: int,
) -> StageResult:
    try:
        client_id = str(uuid.UUID(client_id))
    except (ValueError, TypeError):
        raise CaptureRejected("capture id must be a UUID") from None
    if source not in SOURCES:
        raise CaptureRejected(f"unknown source {source!r}")
    if not 1 <= len(files) <= MAX_FILES:
        raise CaptureRejected(f"a capture needs 1 to {MAX_FILES} files")

    existing = repo.by_client_id(conn, client_id)
    if existing:
        return StageResult(existing.id, client_id, existing.status, created=False)

    staging_root.mkdir(parents=True, exist_ok=True)
    temp_dir = staging_root / f".{client_id}.{uuid.uuid4().hex}.partial"
    final_dir = staging_root / client_id
    temp_dir.mkdir()
    committed = False
    moved = False
    try:
        written = [_write(f, temp_dir, seq, max_bytes) for seq, f in enumerate(files)]
        if len(written) > 1 and any(f.mime in filetypes.WHOLE_FILE_MIMES for f in written):
            raise CaptureRejected(
                "Word, Excel and email files are kept one per document; send them on their own"
            )
        try:
            with transaction(conn):
                capture_id = repo.insert(conn, client_id, source, hints)
                if final_dir.exists():  # leftovers from a crash before an earlier commit
                    shutil.rmtree(final_dir)
                temp_dir.rename(final_dir)
                moved = True
                for f in written:
                    repo.insert_file(
                        conn,
                        capture_id,
                        CaptureFile(
                            f.seq,
                            final_dir / f.path.name,
                            f.mime,
                            f.size,
                            f.sha256,
                            f.original_name,
                        ),
                    )
                queue.enqueue(
                    conn,
                    "upload",
                    {"capture_id": capture_id},
                    dedupe_key=f"upload:{capture_id}",
                    priority=10,
                    max_attempts=8,
                )
            committed = True
        except sqlite3.IntegrityError:
            # A concurrent retry of the same capture won the race; ours is redundant.
            existing = repo.by_client_id(conn, client_id)
            if existing is None:
                raise
            return StageResult(existing.id, client_id, existing.status, created=False)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
        if moved and not committed:
            shutil.rmtree(final_dir, ignore_errors=True)
    return StageResult(capture_id, client_id, "staged", created=True)


def discard_staging(staging_root: Path, client_id: str) -> None:
    """Remove a capture's staged files once the vault holds a verified copy."""
    shutil.rmtree(staging_root / client_id, ignore_errors=True)
