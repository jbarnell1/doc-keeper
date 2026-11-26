"""``dk`` command line: operational tasks that do not belong in the web UI."""

from __future__ import annotations

import argparse
import json
import sys

from doc_keeper.config import get_settings
from doc_keeper.db.connection import session
from doc_keeper.db.migrate import migrate
from doc_keeper.jobs import queue
from doc_keeper.paperless import open_client
from doc_keeper.paperless.taxonomy import Taxonomy


def _cmd_migrate(_: argparse.Namespace) -> int:
    with session() as conn:
        applied = migrate(conn)
    print("applied: " + (", ".join(applied) if applied else "nothing (up to date)"))
    return 0


def _cmd_jobs(_: argparse.Namespace) -> int:
    with session() as conn:
        print(json.dumps(queue.counts(conn), indent=2))
    return 0


def _cmd_paths(_: argparse.Namespace) -> int:
    s = get_settings()
    for name in (
        "db_path",
        "staging_dir",
        "derived_dir",
        "paperless_export_dir",
        "db_snapshot_dir",
        "restic_local_repo",
    ):
        print(f"{name:22} {getattr(s, name)}")
    return 0


def _cmd_vault_check(_: argparse.Namespace) -> int:
    with open_client() as client:
        ok = client.ping()
    print("vault reachable" if ok else "vault NOT reachable (is it running? is the token set?)")
    return 0 if ok else 1


def _cmd_vault_bootstrap(_: argparse.Namespace) -> int:
    with open_client() as client:
        created = Taxonomy(client).bootstrap()
    print("created: " + ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in created.items()))
    return 0


def _cmd_vault_resync(_: argparse.Namespace) -> int:
    from doc_keeper.paperless.sync import request_full_resync

    with session() as conn:
        request_full_resync(conn)
    print("queued: the worker will refresh every document's vault fields")
    return 0


def _cmd_reread(args: argparse.Namespace) -> int:
    from doc_keeper.paperless.sync import request_reread

    with session() as conn:
        count = request_reread(conn, None if args.all else args.ids)
    print(f"queued {count} documents to be read again")
    return 0


def _cmd_reindex(args: argparse.Namespace) -> int:
    from doc_keeper.documents import repo

    with session() as conn:
        ids = sorted(repo.live_ids(conn)) if args.all else args.ids
        for pid in ids:
            queue.enqueue(
                conn, "index", {"paperless_id": pid}, dedupe_key=f"index:{pid}", priority=80
            )
    print(f"queued {len(ids)} documents for indexing")
    return 0


def _cmd_suggest(args: argparse.Namespace) -> int:
    from doc_keeper.documents import repo
    from doc_keeper.inventory import suggestions

    with session() as conn:
        ids = sorted(repo.live_ids(conn)) if args.all else args.ids
        added = sum(suggestions.suggest_for_document(conn, pid) for pid in ids)
    print(f"{added} new suggestions from {len(ids)} documents")
    return 0


def _cmd_backup(args: argparse.Namespace) -> int:
    import tempfile
    from pathlib import Path

    from doc_keeper.backup import jobs as backup_jobs
    from doc_keeper.backup import steps
    from doc_keeper.services import Services

    svc = Services.build()
    try:
        if args.action == "now":
            report = backup_jobs.run_backup(svc, allow_shrink=args.allow_shrink)
            for s in report.steps:
                print(f"{'ok  ' if s['ok'] else 'FAIL'} {s['step']}: {s['detail']}")
            return 0 if report.ok else 1
        restic = backup_jobs.restic_for(svc.settings)
        repo = dict(backup_jobs.repos(svc.settings)).get(
            args.repo, str(svc.settings.restic_local_repo)
        )
        with tempfile.TemporaryDirectory(prefix="dk-restore-") as tmp:
            restic.restore_latest(repo, Path(tmp))
            exported = next(Path(tmp).rglob("paperless-export"), None)
            if exported is None:
                print("FAIL: no Paperless export found in the latest snapshot")
                return 1
            result = steps.verify_export(exported)
            try:
                snapshot = f"ok: database snapshot {steps.verify_db_snapshot(Path(tmp))} is intact"
            except steps.StepFailed as exc:
                snapshot, result = f"FAIL: {exc}", steps.Verification(0, [], [])
        print(snapshot)
        print(
            f"{'ok' if result.ok else 'FAIL'}: {result.checked} originals checked, "
            f"{len(result.missing)} missing, {len(result.mismatched)} changed"
        )
        for name in result.missing + result.mismatched:
            print("  ", name)
        return 0 if result.ok else 1
    finally:
        svc.close()


def _cmd_email(args: argparse.Namespace) -> int:
    from doc_keeper.notify import alerts, digest, mailer
    from doc_keeper.services import Services

    svc = Services.build()
    try:
        if args.action == "test":
            alerts.send_test(svc)
        else:
            mailer.send(svc.settings, digest.weekly(svc.conn, svc.settings.public_url))
    except mailer.MailNotConfigured as exc:
        print(f"not sent: {exc}")
        return 1
    finally:
        svc.close()
    print(f"sent to {svc.settings.mail_to}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dk", description="Doc Keeper operations")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate", help="apply database migrations").set_defaults(fn=_cmd_migrate)
    sub.add_parser("jobs", help="job queue counts").set_defaults(fn=_cmd_jobs)
    sub.add_parser("paths", help="show storage paths").set_defaults(fn=_cmd_paths)
    reread = sub.add_parser("reread", help="read documents again with the current pipeline")
    reread.add_argument("ids", nargs="*", type=int, help="Paperless document ids")
    reread.add_argument("--all", action="store_true", help="every document")
    reread.set_defaults(fn=_cmd_reread)
    reindex = sub.add_parser("reindex", help="rebuild search chunks and vectors")
    reindex.add_argument("ids", nargs="*", type=int, help="Paperless document ids")
    reindex.add_argument("--all", action="store_true", help="every document")
    reindex.set_defaults(fn=_cmd_reindex)
    suggest = sub.add_parser("suggest", help="propose things and plans from readings")
    suggest.add_argument("ids", nargs="*", type=int, help="Paperless document ids")
    suggest.add_argument("--all", action="store_true", help="every document")
    suggest.set_defaults(fn=_cmd_suggest)
    backup = sub.add_parser("backup", help="back up now, or prove a restore works")
    backup.add_argument("action", choices=("now", "verify"))
    backup.add_argument("--repo", default="this PC", help='"this PC" or "Backblaze B2"')
    backup.add_argument(
        "--allow-shrink", action="store_true", help="export even if the vault shrank by half"
    )
    backup.set_defaults(fn=_cmd_backup)
    email = sub.add_parser("email", help="send a test email or this week's digest now")
    email.add_argument("action", choices=("test", "digest"))
    email.set_defaults(fn=_cmd_email)
    vault = sub.add_parser("vault", help="Paperless vault").add_subparsers(
        dest="vault", required=True
    )
    vault.add_parser("check", help="can Keeper reach the vault").set_defaults(fn=_cmd_vault_check)
    vault.add_parser("bootstrap", help="create Keeper's types, tags and fields").set_defaults(
        fn=_cmd_vault_bootstrap
    )
    vault.add_parser("resync", help="refresh every document's vault fields").set_defaults(
        fn=_cmd_vault_resync
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.fn(args))


if __name__ == "__main__":
    sys.exit(main())
