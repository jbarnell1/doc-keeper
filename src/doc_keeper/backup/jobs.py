"""Scheduled durability jobs (ADR-005): nightly backup, weekly upkeep, monthly read-back check.

Every run records what happened per step in ``state`` (shown on the Status page and in the weekly
email). A failed step does not stop the others: if the Paperless export fails, last night's export
plus tonight's database snapshot are still backed up.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from doc_keeper import activity
from doc_keeper.backup import steps
from doc_keeper.clock import iso_now
from doc_keeper.config import Settings
from doc_keeper.db import state
from doc_keeper.jobs.queue import Job
from doc_keeper.jobs.runner import Registry
from doc_keeper.services import Services

log = logging.getLogger(__name__)
LAST_BACKUP = "backup.last"
LAST_MAINTENANCE = "backup.maintenance"
LAST_CHECK = "backup.check"


@dataclass
class Report:
    started: str = field(default_factory=iso_now)
    steps: list[dict[str, Any]] = field(default_factory=list)

    def attempt(self, name: str, action: Callable[[], object]) -> bool:
        began = time.monotonic()
        try:
            detail = action()
            self.steps.append(
                {
                    "step": name,
                    "ok": True,
                    "detail": str(detail or "done"),
                    "seconds": round(time.monotonic() - began, 1),
                }
            )
            return True
        except Exception as exc:  # recorded and surfaced; the next step still runs
            log.exception("backup step %s failed", name)
            self.steps.append(
                {
                    "step": name,
                    "ok": False,
                    "detail": str(exc)[:500],
                    "seconds": round(time.monotonic() - began, 1),
                }
            )
            return False

    @property
    def ok(self) -> bool:
        return all(s["ok"] for s in self.steps)

    def as_json(self) -> str:
        return json.dumps(
            {"at": self.started, "finished": iso_now(), "ok": self.ok, "steps": self.steps}
        )


def repos(settings: Settings) -> list[tuple[str, str]]:
    found = [("this PC", str(settings.restic_local_repo))]
    if settings.restic_b2_repo:
        found.append(("Backblaze B2", settings.restic_b2_repo))
    return found


def restic_for(settings: Settings, run: steps.Runner = steps.default_runner) -> steps.Restic:
    return steps.Restic(
        settings.restic_binary, steps.ensure_password(settings.restic_password_file), run
    )


def run_backup(
    svc: Services, run: steps.Runner = steps.default_runner, *, allow_shrink: bool = False
) -> Report:
    settings = svc.settings
    report = Report()

    def export() -> str:
        if not allow_shrink:
            exported = steps.exported_count(settings.paperless_export_dir)
            steps.guard_shrink(len(svc.paperless.all_document_ids()), exported)
        return steps.export_paperless(
            settings.paperless_compose_dir / "pl.sh", settings.paperless_export_dir, run
        )

    report.attempt("Export vault", export)
    report.attempt(
        "Snapshot Keeper database",
        lambda: steps.snapshot_db(settings.db_path, settings.db_snapshot_dir).name,
    )
    restic = restic_for(settings, run)
    sources = [settings.paperless_export_dir, settings.db_snapshot_dir]
    for label, repo in repos(settings):

        def backup(repo: str = repo) -> str:
            created = restic.ensure_repo(repo)
            return ("new repository; " if created else "") + restic.backup(repo, sources)

        report.attempt(f"Back up to {label}", backup)
    state.put(svc.conn, LAST_BACKUP, report.as_json())
    activity.add(svc.conn, "backup", "Backup finished" if report.ok else "Backup had problems")
    return report


def handle_backup(svc: Services, job: Job) -> None:
    report = run_backup(svc)
    if not report.ok:
        from doc_keeper.notify import alerts

        alerts.backup_failed(svc, report)


def handle_maintenance(svc: Services, job: Job) -> None:
    settings = svc.settings
    report = Report()
    restic = restic_for(settings)
    for label, repo in repos(settings):
        report.attempt(f"Prune {label}", lambda repo=repo: restic.forget_prune(repo))
    report.attempt("Vault integrity check", lambda: _sanity_check(settings.paperless_compose_dir))
    state.put(svc.conn, LAST_MAINTENANCE, report.as_json())


def handle_check(svc: Services, job: Job) -> None:
    report = Report()
    restic = restic_for(svc.settings)
    for label, repo in repos(svc.settings):
        report.attempt(f"Read back {label}", lambda repo=repo: restic.check(repo))
    state.put(svc.conn, LAST_CHECK, report.as_json())


def _sanity_check(compose_dir: Path, run: steps.Runner = steps.default_runner) -> str:
    """Paperless's own checker: missing files, checksum mismatches, orphans."""
    result = run(
        [str(compose_dir / "pl.sh"), "manage", "document_sanity_checker", "--no-progress-bar"],
        timeout=3600,
    )
    output = (result.stdout + result.stderr).strip()
    problems = [line for line in output.splitlines() if "ERROR" in line.upper()]
    if result.returncode != 0 or problems:
        raise steps.StepFailed("; ".join(problems[:5]) or f"exit {result.returncode}")
    return "no problems found"


def last(svc_conn: Any, key: str = LAST_BACKUP) -> dict[str, Any] | None:
    raw = state.get(svc_conn, key)
    return json.loads(raw) if raw else None


def register(registry: Registry[Services]) -> None:
    registry.register("backup")(handle_backup)
    registry.register("backup_maintenance")(handle_maintenance)
    registry.register("backup_check")(handle_check)
