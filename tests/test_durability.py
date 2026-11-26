from __future__ import annotations

import hashlib
import json
import sqlite3
import stat
import subprocess
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Any

import pytest

from doc_keeper.backup import jobs as backup_jobs
from doc_keeper.backup import steps
from doc_keeper.config import get_settings
from doc_keeper.documents import repo as documents
from doc_keeper.jobs.scheduler import DailyAt
from doc_keeper.notify import digest, mailer
from doc_keeper.services import Services
from tests.fakes import FakeOllama, FakePaperless

RESTIC = str(Path.home() / ".local/bin/restic")


class FakeRunner:
    """Records argv; answers from a list of (substring, returncode, stdout) rules."""

    def __init__(self, rules: list[tuple[str, int, str]] | None = None) -> None:
        self.calls: list[list[str]] = []
        self.rules = rules or []

    def __call__(
        self, argv: list[str], *, timeout: float, env: dict | None = None
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(argv))
        joined = " ".join(argv)
        for needle, code, out in self.rules:
            if needle in joined:
                return subprocess.CompletedProcess(argv, code, out, "boom" if code else "")
        return subprocess.CompletedProcess(argv, 0, "", "")


def _export(root: Path, files: dict[str, bytes], tamper: str | None = None) -> Path:
    for name, data in files.items():
        original = root / "originals" / name
        original.parent.mkdir(parents=True, exist_ok=True)
        original.write_bytes(data)
        manifest = root / "json" / f"{name}-manifest.json"
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(
            json.dumps(
                [
                    {
                        "model": "documents.document",
                        "pk": 1,
                        "__exported_file_name__": f"originals/{name}",
                        "fields": {"checksum": hashlib.sha256(data).hexdigest()},
                    }
                ]
            )
        )
    if tamper:
        (root / "originals" / tamper).write_bytes(b"changed")
    return root


def test_snapshot_is_consistent_checked_and_pruned(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    db = Path(conn.execute("PRAGMA database_list").fetchone()[2])
    documents.ensure(conn, 1, "Passport")
    dest = tmp_path / "snaps"
    for n in range(3):
        (dest / f"keeper-2026010{n}-000000.db").parent.mkdir(exist_ok=True)
        (dest / f"keeper-2026010{n}-000000.db").write_bytes(b"old")
    snap = steps.snapshot_db(db, dest, keep=2)
    copy = sqlite3.connect(snap)
    assert copy.execute("SELECT title FROM documents").fetchone()[0] == "Passport"
    assert len(list(dest.glob("keeper-*.db"))) == 2 and snap.exists()


def test_password_file_is_private_and_stable(tmp_path: Path) -> None:
    path = steps.ensure_password(tmp_path / "cfg" / "restic-password")
    first = path.read_text()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and len(first.strip()) >= 40
    assert steps.ensure_password(path).read_text() == first


def test_verify_export_detects_missing_and_changed(tmp_path: Path) -> None:
    good = _export(tmp_path / "a", {"r.jpg": b"receipt", "p.pdf": b"passport"})
    assert steps.verify_export(good).ok and steps.verify_export(good).checked == 2
    bad = _export(tmp_path / "b", {"r.jpg": b"receipt", "p.pdf": b"passport"}, tamper="p.pdf")
    (bad / "originals" / "r.jpg").unlink()
    result = steps.verify_export(bad)
    assert not result.ok and result.missing == ["originals/r.jpg"]
    assert result.mismatched == ["originals/p.pdf"]
    assert not steps.verify_export(tmp_path / "empty").ok  # nothing checked is not a pass


def test_export_is_not_refreshed_from_an_emptied_vault(tmp_path: Path) -> None:
    export = _export(tmp_path / "x", {f"{n}.pdf": b"%d" % n for n in range(24)})
    assert steps.exported_count(export) == 24
    with pytest.raises(steps.StepFailed, match="allow-shrink"):
        steps.guard_shrink(0, steps.exported_count(export))
    steps.guard_shrink(12, 24)  # half is still allowed
    steps.guard_shrink(0, 5)  # small archives: deleting test documents is normal


def test_restic_wrapper_initializes_once_and_reads_summary(tmp_path: Path) -> None:
    summary = json.dumps(
        {
            "message_type": "summary",
            "snapshot_id": "abcdef1234",
            "files_new": 3,
            "data_added": 2_500_000,
        }
    )
    run = FakeRunner([("cat config", 1, ""), ("backup", 0, "progress\n" + summary)])
    restic = steps.Restic("restic", tmp_path / "pw", run)
    assert restic.ensure_repo("/repo") is True
    assert restic.backup("/repo", [tmp_path]) == "snapshot abcdef12: 3 new files, 2.5 MB added"
    assert [c[5] for c in run.calls] == ["cat", "init", "backup"]
    assert run.calls[1][:3] == ["restic", "-r", "/repo"] and "--password-file" in run.calls[1]


def _svc(conn: sqlite3.Connection) -> Services:
    return Services(
        settings=get_settings(),
        conn=conn,
        paperless=FakePaperless().client(),
        ollama=FakeOllama().client(),
    )


def test_backup_job_keeps_going_after_a_failed_step(
    conn: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DK_STATE_DIR", str(tmp_path))  # the conn fixture lives at tmp/keeper.db
    get_settings.cache_clear()
    run = FakeRunner([("document_exporter", 1, "")])
    report = backup_jobs.run_backup(_svc(conn), run)
    names = [(s["step"], s["ok"]) for s in report.steps]
    assert names[0] == ("Export vault", False)
    assert ("Snapshot Keeper database", True) in names and ("Back up to this PC", True) in names
    saved = backup_jobs.last(conn)
    assert saved["ok"] is False and saved["steps"][0]["detail"].startswith("Paperless export")


@pytest.mark.skipif(not Path(RESTIC).exists(), reason="restic not installed")
def test_real_restic_round_trip_restores_every_original(tmp_path: Path) -> None:
    export = _export(
        tmp_path / "data" / "paperless-export",
        {"2026/Receipt/tv.jpg": b"tv receipt", "2026/Identity/pass.pdf": b"pp"},
    )
    restic = steps.Restic(RESTIC, steps.ensure_password(tmp_path / "pw"))
    repo = str(tmp_path / "repo")
    assert restic.ensure_repo(repo) is True and restic.ensure_repo(repo) is False
    assert "snapshot" in restic.backup(repo, [export])
    restored = restic.restore_latest(repo, tmp_path / "restore")
    found = next(restored.rglob("paperless-export"))
    assert steps.verify_export(found).checked == 2 and steps.verify_export(found).ok
    assert "checked" in restic.check(repo, "100%")


def test_restored_db_snapshot_is_checked(conn: sqlite3.Connection, tmp_path: Path) -> None:
    db = Path(conn.execute("PRAGMA database_list").fetchone()[2])
    steps.snapshot_db(db, tmp_path / "restore" / "snaps")
    assert steps.verify_db_snapshot(tmp_path / "restore").startswith("keeper-")
    with pytest.raises(steps.StepFailed):
        steps.verify_db_snapshot(tmp_path / "nothing")


def test_weekly_digest_lists_dates_without_identifiers(conn: sqlite3.Connection) -> None:
    documents.ensure(conn, 7, "US passport")
    documents.save_enrichment(
        conn,
        7,
        doc_type="passport",
        title="US passport",
        summary="",
        issued_on=None,
        expires_on="2026-11-01",
        amount_cents=None,
        currency=None,
        status="ready",
        review_reason=None,
        enrich_version=1,
        keeper_written={},
    )
    documents.replace_model_fields(conn, 7, [("passport_number", "L898902C3", "id", "mrz", 1)])
    mail = digest.weekly(conn, "https://host/docs", today=date(2026, 10, 4))
    assert "Passport expires: US passport (2026-11-01, in 28 days)" in mail.text
    assert "https://host/docs/d/7" in mail.html and "L898902C3" not in mail.text + mail.html
    assert "No backup has run yet" in mail.text and mail.subject.startswith("Doc Keeper weekly")


def test_urgent_reminders_go_out_once_per_threshold(conn: sqlite3.Connection) -> None:
    documents.ensure(conn, 8, "Car registration")
    documents.save_enrichment(
        conn,
        8,
        doc_type="vehicle_registration",
        title="Car registration",
        summary="",
        issued_on=None,
        expires_on="2026-10-10",
        amount_cents=None,
        currency=None,
        status="ready",
        review_reason=None,
        enrich_version=1,
        keeper_written={},
    )
    first = digest.due_urgent(conn, today=date(2026, 10, 4))
    assert [r.source_id for r in first] == [8]
    digest.mark_sent(conn, first)
    assert digest.due_urgent(conn, today=date(2026, 10, 5)) == []  # still inside the 7-day band
    assert [r.source_id for r in digest.due_urgent(conn, today=date(2026, 10, 9))] == [8]  # 1 day


def test_mailer_uses_tls_and_login(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: dict[str, Any] = {}

    class FakeSMTP:
        def __init__(self, host: str, port: int) -> None:
            sent["server"] = (host, port)

        def __enter__(self) -> FakeSMTP:
            return self

        def __exit__(self, *exc: object) -> None:
            pass

        def starttls(self) -> None:
            sent["tls"] = True

        def login(self, user: str, password: str) -> None:
            sent["login"] = user

        def send_message(self, message: Any) -> None:
            sent["to"] = message["To"]

    monkeypatch.setenv("DK_SMTP_USER", "me@example.com")
    monkeypatch.setenv("DK_SMTP_PASSWORD", "app-password")
    monkeypatch.setenv("DK_MAIL_TO", "me+docs@example.com")
    get_settings.cache_clear()
    mailer.send(get_settings(), mailer.Mail("s", "t", "<p>h</p>"), smtp=FakeSMTP)
    assert sent == {
        "server": ("smtp.gmail.com", 587),
        "tls": True,
        "login": "me@example.com",
        "to": "me+docs@example.com",
    }
    monkeypatch.setenv("DK_MAIL_TO", "")
    get_settings.cache_clear()
    with pytest.raises(mailer.MailNotConfigured):
        mailer.send(get_settings(), mailer.Mail("s", "t", "h"))


def test_digest_day_comes_from_settings(conn: sqlite3.Connection) -> None:
    from doc_keeper.db import settings as tunables
    from doc_keeper.jobs.handlers import _digest_day

    tunables.set_value(conn, "digest_weekday", "mon")
    rule = DailyAt(lambda c: time(8), weekdays=_digest_day)
    monday = datetime(2026, 10, 5, 14, tzinfo=UTC)  # 09:00 Chicago, a Monday
    assert rule.due(conn, None, monday) and not rule.due(
        conn, None, datetime(2026, 10, 6, 14, tzinfo=UTC)
    )


def test_status_and_settings_pages(client: Any) -> None:
    page = client.get("/status").text
    assert "Nightly backup" in page and "Not run yet" in page
    response = client.post("/settings/email-test", follow_redirects=False)
    assert "Email%20failed" in response.headers["location"]
