"""Command-line interface for the standalone Kalika Weighing Bridge."""
from __future__ import annotations

import argparse
import json
import sys

from . import __version__
from .bridge import WeighingBridge
from .config import ConfigError, load_config
from .parser import parse_frame
from .queue import QueueStore
from . import windows_service as winsvc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kalika-bridge")
    parser.add_argument("--config", default="config.toml",
                        help="Path to Bridge TOML config")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("run", help="Run the Bridge in the foreground (laptop testing)")
    sub.add_parser("status", help="Print Bridge queue/receiver/forwarder status")
    sub.add_parser("install", help="Install the Windows Service (Windows only)")
    sub.add_parser("update", help="Refresh service registration after code update")
    sub.add_parser("uninstall", help="Remove the Windows Service")
    sub.add_parser("start", help="Start the Windows Service")
    sub.add_parser("stop", help="Stop the Windows Service")
    sub.add_parser("restart", help="Restart the Windows Service")
    sub.add_parser("run-service", help="Windows SCM entrypoint; use install instead")

    queue_status = sub.add_parser("queue-status", help="Print SQLite queue counters")
    queue_status.add_argument("--items", action="store_true")

    requeue = sub.add_parser("requeue", help="Return a review/failed item to PENDING")
    requeue.add_argument("uid")

    purge = sub.add_parser("purge", help="Delete acknowledged rows under retention policy")
    purge.add_argument("--days", type=int, default=None)
    purge.add_argument("--max-rows", type=int, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    try:
        if args.command == "run":
            config = load_config(args.config)
            WeighingBridge(config).run_forever()
            return 0

        if args.command == "status":
            config = load_config(args.config)
            print(json.dumps(WeighingBridge(config).status(), indent=2, default=str))
            return 0

        if args.command == "queue-status":
            config = load_config(args.config)
            store = QueueStore(config.queue.db_path)
            result = store.stats()
            if args.items:
                with store._session() as conn:
                    result["items"] = [
                        dict(row) for row in conn.execute(
                            "SELECT uid, status, attempts, received_at, "
                            "last_http_status, erp_status, last_error "
                            "FROM transactions ORDER BY received_at"
                        )
                    ]
            print(json.dumps(result, indent=2, default=str))
            return 0

        if args.command == "requeue":
            config = load_config(args.config)
            store = QueueStore(config.queue.db_path)
            row = store.get(args.uid)
            if row is None:
                print("uid not found")
                return 1
            if row["payload_json"]:
                ok = store.requeue(args.uid)
                print("requeued" if ok else "requeue failed")
                return 0 if ok else 1
            # Parse-failed rows must be reparsed from raw bytes before retry.
            try:
                slip = parse_frame(row["raw_frame"],
                                   encoding=config.server.encoding,
                                   machine_id=config.erp.bridge_id)
                payload = slip.to_payload(transaction_id=args.uid)
                if not payload.get("weighed_at"):
                    # This row was queued before a parse succeeded. Use the
                    # queue's original first-received instant, not the later
                    # reparse/requeue time, and keep it immutable thereafter.
                    payload["weighed_at"] = row["received_at"]
                    payload["weighed_at_source"] = "BRIDGE_RECEIVED"
            except Exception as exc:
                print(f"still unparseable; not requeued: {exc}", file=sys.stderr)
                return 1
            ok = store.requeue(args.uid, payload=payload,
                               parser_version=__version__)
            print("reparsed and requeued" if ok else "requeue failed")
            return 0 if ok else 1

        if args.command == "purge":
            config = load_config(args.config)
            store = QueueStore(config.queue.db_path)
            result = store.purge_terminal(
                retention_days=(config.queue.retention_days
                                if args.days is None else args.days),
                retention_max_rows=(config.queue.retention_max_rows
                                    if args.max_rows is None else args.max_rows),
            )
            print(json.dumps(result, indent=2))
            return 0

        if not winsvc.service_available():
            raise ConfigError("Windows Service commands require Windows + pywin32")

        if args.command == "install":
            winsvc.install_service()
        elif args.command == "update":
            winsvc.update_service()
        elif args.command == "uninstall":
            winsvc.win32serviceutil.RemoveService(winsvc.SERVICE_NAME)
        elif args.command == "start":
            winsvc.win32serviceutil.StartService(winsvc.SERVICE_NAME)
        elif args.command == "stop":
            winsvc.win32serviceutil.StopService(winsvc.SERVICE_NAME)
        elif args.command == "restart":
            winsvc.win32serviceutil.RestartService(winsvc.SERVICE_NAME)
        elif args.command == "run-service":
            winsvc.handle_command_line()
        return 0
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Bridge command failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
