"""Task validation, execution, process supervision and background launching."""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import providers, store
from .errors import LinkError

ROLES = ("ask", "review", "execute")
MAX_PROMPT_UNITS = 20000
HEARTBEAT_SECONDS = 3.0
MODEL_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")
ROUTING_ID_PATTERN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")


def validate_request(request: dict[str, Any]) -> None:
    """Validate a normalized task request before any job directory or process is created."""
    if os.environ.get(providers.CHILD_MARKER):
        raise LinkError("Recursive delegation is disabled")
    target = request.get("to")
    if target not in providers.TARGETS:
        raise LinkError("Target must be codex or agy")
    text = request.get("text")
    if (
        not isinstance(text, str)
        or not text.strip()
        or "\0" in text
        or len(text.encode("utf-16-le", "surrogatepass")) > MAX_PROMPT_UNITS * 2
    ):
        raise LinkError("Prompt must contain 1 to 20000 UTF-16 code units and no NUL characters")
    timeout = request.get("timeout", 180)
    if (
        not isinstance(timeout, int)
        or isinstance(timeout, bool)
        or not 5 <= timeout <= 3600
    ):
        raise LinkError("Timeout must be between 5 and 3600 seconds")
    role = request.get("role") or "ask"
    if role not in ROLES:
        raise LinkError("Role must be ask, review, or execute")
    if role == "review" and request.get("edit"):
        raise LinkError("Review tasks are read-only and cannot be combined with --edit")
    model = request.get("model")
    if model is not None and (
        not isinstance(model, str) or not MODEL_ID_PATTERN.fullmatch(model)
    ):
        raise LinkError("Invalid model identifier")
    effort = request.get("effort")
    if effort is not None and effort not in providers.EFFORT_LEVELS:
        raise LinkError("Effort must be one of: " + ", ".join(providers.EFFORT_LEVELS))
    if request.get("edit") and not request.get("cwd"):
        raise LinkError("Editing requires an explicit --cwd")
    if request.get("session") or request.get("project"):
        if target != "agy" or request.get("cwd") or request.get("edit"):
            raise LinkError(
                "Session routing is only supported for read-only agy tasks without --cwd or --edit"
            )
        for key in ("session", "project"):
            value = request.get(key)
            if value is not None and (
                not isinstance(value, str) or not ROUTING_ID_PATTERN.fullmatch(value)
            ):
                raise LinkError(f"Invalid {key} identifier")
    if request.get("cwd") is not None:
        store.resolve_workspace_dir(request.get("cwd"))


def _terminate_process(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        taskkill = Path(os.environ.get("SystemRoot", "C:\\Windows")) / "System32" / "taskkill.exe"
        try:
            subprocess.run(
                [str(taskkill), "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                timeout=8,
                creationflags=providers.CREATE_NO_WINDOW,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
        if proc.poll() is None:
            with contextlib.suppress(OSError):
                proc.kill()
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        deadline = time.monotonic() + 0.5
        while proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        with contextlib.suppress(OSError):
            proc.kill()


def _run_child(
    folder: Path,
    meta: dict[str, Any],
    timeout: int,
    cwd: Path,
    command: list[str],
    payload: bytes,
    env: dict[str, str],
) -> tuple[str, int, bytes, bytes]:
    started = time.monotonic()
    try:
        proc = subprocess.Popen(
            command,
            cwd=cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=providers.CREATE_NO_WINDOW,
            start_new_session=os.name != "nt",
        )
    except OSError as exc:
        raise LinkError("Provider executable could not be started") from exc
    executor = ThreadPoolExecutor(max_workers=1)
    outcome: str | None = None
    try:
        future = executor.submit(proc.communicate, payload)
        last_heartbeat = 0.0
        while not future.done():
            elapsed = time.monotonic() - started
            if (folder / "cancel").exists():
                outcome = "cancelled"
                break
            if elapsed >= timeout:
                outcome = "timeout"
                break
            if elapsed - last_heartbeat >= HEARTBEAT_SECONDS:
                meta["heartbeat"] = store.utc_now()
                meta["seconds"] = round(elapsed, 1)
                with contextlib.suppress(OSError, LinkError):
                    store.save_state(folder, meta)
                last_heartbeat = elapsed
            time.sleep(0.1)
        if outcome is not None:
            _terminate_process(proc)
        try:
            stdout, stderr = future.result()
        except (OSError, subprocess.SubprocessError) as exc:
            if outcome is None:
                raise LinkError("Provider process communication failed") from exc
            stdout, stderr = b"", b""
        if outcome is not None:
            return outcome, -1, stdout, stderr
        return "finished", int(proc.returncode or 0), stdout, stderr
    finally:
        if proc.poll() is None:
            _terminate_process(proc)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                with contextlib.suppress(Exception):
                    stream.close()
        with contextlib.suppress(Exception):
            proc.wait(timeout=2)
        executor.shutdown(wait=True)


def run_job(folder: Path, request: dict[str, Any]) -> int:
    """Execute one claimed job and persist its final state and answer."""
    validate_request(request)
    meta = store.read_state(folder)
    if (
        meta.get("status") != "queued"
        or meta.get("to") != request.get("to")
        or bool(meta.get("edit")) != bool(request.get("edit"))
    ):
        raise LinkError("Invalid worker state")
    try:
        with (folder / "claim").open("x"):
            pass
    except FileExistsError as exc:
        raise LinkError("Task was already claimed") from exc
    started = time.monotonic()
    meta.update(status="running", started=store.utc_now())
    store.save_state(folder, meta)
    try:
        with contextlib.ExitStack() as stack:
            if request.get("edit"):
                stack.enter_context(store.exclusive_lock("workspace-edit"))
            if request.get("session"):
                stack.enter_context(store.exclusive_lock("session:" + str(request["session"])))
                request["project"] = store.resume_session(
                    str(request["session"]), request.get("project"), folder.name
                )
            if (folder / "cancel").exists():
                meta["status"] = "cancelled"
                return 2
            work = folder / "work"
            store.ensure_private_dir(work)
            cwd = (
                store.resolve_workspace_dir(request.get("cwd"))
                if request.get("cwd")
                else work
            )
            prefix, info = providers.probe(str(request["to"]), work)
            command, payload = providers.build_command(str(request["to"]), request, prefix, info)
            if (folder / "cancel").exists():
                meta["status"] = "cancelled"
                return 2
            env = providers.child_env(prefix)
            outcome, returncode, stdout, stderr = _run_child(
                folder, meta, int(request["timeout"]), cwd, command, payload, env
            )
            if outcome != "finished":
                meta["status"] = outcome
                return 2
            if returncode != 0:
                code = providers.classify_failure(stdout + b"\n" + stderr)
                raise LinkError(code or f"CLI_EXIT_{returncode}")
            answer, session_id = providers.parse_response(str(request["to"]), stdout)
            if request.get("session") and session_id != request["session"]:
                raise LinkError("Provider replied from a different session")
            store.save_answer(folder, answer)
            meta["status"] = "done"
            if session_id is not None:
                meta["session"] = session_id
            return 0
    except LinkError as exc:
        meta.update(status="failed", error=str(exc))
        return 1
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        meta.update(status="failed", error=type(exc).__name__)
        return 1
    finally:
        if meta.get("status") == "running":
            meta["status"] = "interrupted"
        meta["finished"] = store.utc_now()
        meta["seconds"] = round(time.monotonic() - started, 1)
        meta.pop("answer", None)
        with contextlib.suppress(OSError, LinkError):
            store.save_state(folder, meta)


def _entry_script() -> Path:
    return Path(__file__).resolve().parents[1] / "bin" / "agent_link.py"


def launch_request(request: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """Validate, create a job, then run it in the foreground or a detached worker."""
    validate_request(request)
    folder = store.create_job_dir()
    meta: dict[str, Any] = {
        "id": folder.name,
        "to": request["to"],
        "role": request.get("role") or "ask",
        "model": request.get("model"),
        "effort": request.get("effort"),
        "session": request.get("session"),
        "status": "queued",
        "edit": bool(request.get("edit")),
        "created": store.utc_now(),
    }
    store.save_state(folder, meta)
    if not request.get("background"):
        code = run_job(folder, request)
        return store.show_job(folder), code
    try:
        child = subprocess.Popen(
            [sys.executable, str(_entry_script()), "_worker", folder.name],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=providers.CREATE_NO_WINDOW,
            start_new_session=os.name != "nt",
            close_fds=True,
        )
        assert child.stdin is not None
        with child.stdin:
            child.stdin.write(json.dumps(request, ensure_ascii=False).encode("utf-8"))
    except OSError as exc:
        meta.update(
            status="failed",
            error="Cannot launch background worker",
            finished=store.utc_now(),
        )
        store.save_state(folder, meta)
        return meta, 1
    return meta, 0
