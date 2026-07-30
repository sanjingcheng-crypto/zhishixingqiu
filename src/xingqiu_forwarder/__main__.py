from __future__ import annotations

import argparse
import json

from .paths import AppPaths
from .security import WindowsDpapiProtector
from .storage import Storage
from .version import APP_NAME, VERSION


def doctor() -> int:
    paths = AppPaths.discover()
    paths.ensure()
    Storage(paths.database, WindowsDpapiProtector())
    print(
        json.dumps(
            {
                "status": "ok",
                "app": APP_NAME,
                "version": VERSION,
                "data_root": str(paths.root),
            },
            ensure_ascii=False,
        )
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="xingqiu-forwarder")
    parser.add_argument("--version", action="version", version=VERSION)
    subparsers = parser.add_subparsers(dest="command")
    subparsers.add_parser("doctor")
    shutdown_parser = subparsers.add_parser("shutdown")
    shutdown_parser.add_argument("--event-name", default="")
    uninstall_parser = subparsers.add_parser("uninstall-cleanup")
    uninstall_parser.add_argument("--clear-credentials", action="store_true")
    worker_parser = subparsers.add_parser("worker")
    worker_parser.add_argument("action", choices=("check-skill", "check-browser"))
    args = parser.parse_args()
    if args.command == "doctor":
        return doctor()
    if args.command == "shutdown":
        from .desktop_instance import request_running_instance_exit

        request_running_instance_exit(args.event_name or None)
        return 0
    if args.command == "uninstall-cleanup":
        from .uninstall_cleanup import prepare_uninstall

        errors = prepare_uninstall(clear_credentials=args.clear_credentials)
        return 1 if errors else 0
    if args.command == "worker":
        from .worker import check_browser_once, check_skill_once

        try:
            result = check_skill_once() if args.action == "check-skill" else check_browser_once()
            print(result.as_json())
            return 0
        except Exception as error:
            print(json.dumps({"status": "error", "detail": str(error)}, ensure_ascii=False))
            return 1

    from .ui.application import run_application

    return run_application()


if __name__ == "__main__":
    raise SystemExit(main())
