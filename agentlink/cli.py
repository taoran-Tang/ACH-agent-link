"""Command-line interface for ACH-agent-link."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from . import __version__, providers, runner, store
from .errors import LinkError


def emit(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False), flush=True)


class _PipeInput:
    def __init__(self, data: bytes) -> None:
        import io

        self.buffer = io.BytesIO(data)

    def isatty(self) -> bool:
        return False


def _read_text(value: str | None) -> str:
    if value is not None:
        return value
    if sys.stdin.isatty():
        raise LinkError("Provide text as an argument or pipe UTF-8 input on stdin")
    raw = sys.stdin.buffer.read(100000)
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise LinkError("Input must be valid UTF-8") from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-link",
        description="Local collaboration bridge between OpenAI Codex CLI and Antigravity CLI",
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", help="Check provider CLIs and flags without sending a prompt")

    models = sub.add_parser("models", help="List locally advertised models without billing")
    models.add_argument("target", nargs="?", choices=providers.TARGETS)

    ask = sub.add_parser("ask", help="Send a task to codex or agy")
    ask.add_argument("target", choices=providers.TARGETS)
    ask.add_argument("text", nargs="?", help="Task text; defaults to UTF-8 stdin")
    ask.add_argument("--role", choices=runner.ROLES, default="ask")
    ask.add_argument("--model", help="Explicit remote model ID")
    ask.add_argument("--effort", choices=providers.EFFORT_LEVELS)
    ask.add_argument("--cwd", help="Project-relative working directory")
    ask.add_argument("--edit", action="store_true", help="Allow file edits in --cwd")
    ask.add_argument("--session", help="Existing idle Antigravity conversation ID")
    ask.add_argument("--project", help="Antigravity project ID for an existing conversation")
    ask.add_argument("--background", action="store_true", help="Run detached and return job ID")
    ask.add_argument(
        "--allow-argv",
        dest="allow_argv",
        action="store_true",
        help="Legacy agy only: pass prompt as an argument (visible in process list)",
    )
    ask.add_argument("--timeout", type=int, default=180)

    sub.add_parser("list", help="List recent tasks in this workspace")
    get = sub.add_parser("get", help="Show a task and its answer when finished")
    get.add_argument("id")
    wait = sub.add_parser("wait", help="Wait for a task to reach a terminal status")
    wait.add_argument("id")
    wait.add_argument("--seconds", type=int, default=90)
    stop = sub.add_parser("stop", help="Request cancellation of a running task")
    stop.add_argument("id")

    leave = sub.add_parser("leave", help="Store a local note for the other side")
    leave.add_argument("text", nargs="?")
    sub.add_parser("inbox", help="Read unread local notes")
    seen = sub.add_parser("seen", help="Mark a note as read")
    seen.add_argument("id")

    desktop = sub.add_parser("desktop", help="Read-only Antigravity conversation status")
    desktop.add_argument("--titles", action="store_true")
    desktop.add_argument("--id")
    desktop.add_argument("--watch", type=int, default=0)

    worker = sub.add_parser("_worker")
    worker.add_argument("id")
    return parser


def _doctor() -> int:
    cwd = Path.cwd()
    report: dict[str, Any] = {
        "name": "ACH-agent-link",
        "version": __version__,
        "os": sys.platform,
        "python": ".".join(str(part) for part in sys.version_info[:3]),
        "providers": {
            target: providers.describe(target, cwd) for target in providers.TARGETS
        },
    }
    try:
        store.desktop_rows(limit=1)
        report["desktop"] = "available"
    except LinkError as exc:
        report["desktop"] = str(exc)
    emit(report)
    return 0 if all(report["providers"][target]["ready"] for target in providers.TARGETS) else 1


def _models(target: str | None) -> int:
    cwd = Path.cwd()
    if target is not None:
        info = providers.list_models(target, cwd)
        emit(info)
        return 0 if info["available"] else 1
    both = {name: providers.list_models(name, cwd) for name in providers.TARGETS}
    emit(both)
    return 0 if any(item["available"] for item in both.values()) else 1


def _ask(args: argparse.Namespace) -> int:
    request = {
        "to": args.target,
        "text": _read_text(args.text),
        "role": args.role,
        "model": args.model,
        "effort": args.effort,
        "cwd": args.cwd,
        "edit": bool(args.edit),
        "session": args.session,
        "project": args.project,
        "background": bool(args.background),
        "allow_argv": bool(args.allow_argv),
        "timeout": args.timeout,
    }
    state, code = runner.launch_request(request)
    emit(state)
    return code


def _wait(job_id: str, seconds: int) -> int:
    folder = store.job_dir(job_id)
    deadline = time.monotonic() + min(1800, max(0, seconds))
    while (
        store.read_state(folder).get("status") not in store.TERMINAL_STATUSES
        and time.monotonic() < deadline
    ):
        time.sleep(0.2)
    emit(store.show_job(folder))
    return 0


def _stop(job_id: str) -> int:
    folder = store.job_dir(job_id)
    if store.read_state(folder).get("status") not in store.TERMINAL_STATUSES:
        store.write_json(folder / "cancel", {"at": store.utc_now()})
    deadline = time.monotonic() + 10
    while (
        store.read_state(folder).get("status") not in store.TERMINAL_STATUSES
        and time.monotonic() < deadline
    ):
        time.sleep(0.2)
    emit(store.show_job(folder))
    return 0


def _desktop(args: argparse.Namespace) -> int:
    until = time.monotonic() + min(1800, max(0, args.watch))
    previous: Any = None
    while True:
        rows = store.desktop_rows(args.id, bool(args.titles))
        if rows != previous:
            emit(rows)
            previous = rows
        remaining = until - time.monotonic()
        if remaining <= 0:
            return 0
        time.sleep(min(3.0, remaining))


def main(argv: list[str] | None = None) -> int:
    if os.name != "nt":
        os.umask(0o077)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        store.ensure_private_dir(store.state_root())
        if args.command == "doctor":
            return _doctor()
        if args.command == "models":
            return _models(args.target)
        if args.command == "ask":
            return _ask(args)
        if args.command == "list":
            emit(store.list_jobs())
            return 0
        if args.command == "get":
            emit(store.show_job(store.job_dir(args.id)))
            return 0
        if args.command == "wait":
            return _wait(args.id, args.seconds)
        if args.command == "stop":
            return _stop(args.id)
        if args.command == "leave":
            emit(store.mail_command("leave", _read_text(args.text)))
            return 0
        if args.command == "inbox":
            emit(store.mail_command("inbox"))
            return 0
        if args.command == "seen":
            emit(store.mail_command("seen", "", args.id))
            return 0
        if args.command == "desktop":
            return _desktop(args)
        if args.command == "_worker":
            folder = store.job_dir(args.id)
            request = json.load(sys.stdin.buffer)
            return runner.run_job(folder, request)
        raise LinkError("Unknown command")
    except (LinkError, OSError, ValueError, KeyError, TypeError) as exc:
        message = str(exc) if isinstance(exc, LinkError) else type(exc).__name__
        emit({"status": "failed", "error": message})
        return 1
