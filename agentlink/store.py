"""Workspace-scoped state, atomic JSON files, locks, notes and a read-only desktop adapter."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import sqlite3
import time
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .errors import LinkError

Data = dict[str, Any]
TERMINAL_STATUSES = frozenset({"done", "failed", "cancelled", "timeout", "interrupted"})
ID_PATTERN = re.compile(r"^[0-9a-f]{12}$")
STALE_SECONDS = 90.0
INTERNAL_DIRS = {".git", ".agents", ".agent-link", ".ach-agent-link"}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def workspace_root() -> Path:
    """Resolve the shared project root from the installed skill location or cwd."""
    module = Path(__file__).resolve()
    skill_dir = module.parents[1]
    if skill_dir.parent.name == "skills" and skill_dir.parent.parent.name == ".agents":
        return skill_dir.parents[2]
    return Path.cwd().resolve()


def state_root() -> Path:
    base = Path(os.environ.get("ACH_LINK_HOME") or Path.home() / ".ach-agent-link").expanduser()
    if not base.is_absolute():
        raise LinkError("ACH_LINK_HOME must be an absolute path")
    key = hashlib.sha256(os.fsencode(os.path.normcase(str(workspace_root())))).hexdigest()[:20]
    return base / key


def ensure_private_dir(path: Path) -> None:
    if path.is_symlink():
        raise LinkError("Refusing a symlinked state directory")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name != "nt":
        stat = path.stat()
        if stat.st_uid != os.getuid() or stat.st_mode & 0o077:
            raise LinkError("State directory must be private to its owner (mode 0700)")


def read_json(path: Path) -> Data:
    if path.is_symlink():
        raise LinkError("Refusing a symlinked state file")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise LinkError("Cannot read local state") from exc
    if not isinstance(data, dict):
        raise LinkError("Invalid local state")
    return data


def write_json(path: Path, data: Data) -> None:
    if path.is_symlink():
        raise LinkError("Refusing a symlinked state file")
    temp = path.with_name("." + uuid.uuid4().hex + ".tmp")
    try:
        with temp.open("x", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False)
        for attempt in range(6):
            try:
                temp.replace(path)
                return
            except PermissionError:
                if attempt == 5:
                    raise
                time.sleep(0.05)
    finally:
        with contextlib.suppress(FileNotFoundError):
            temp.unlink()


def _within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def resolve_workspace_dir(value: str | None) -> Path:
    """Resolve an optional project-relative working directory with containment checks."""
    root = workspace_root()
    if root == Path(root.anchor) or root == Path.home().resolve():
        raise LinkError("Choose a dedicated project directory")
    try:
        resolved = (root / (value or ".")).resolve(strict=True)
    except OSError as exc:
        raise LinkError("Working directory must exist inside the project") from exc
    if not resolved.is_dir() or not _within(resolved, root):
        raise LinkError("Working directory must be a directory inside the project")
    if any(part in INTERNAL_DIRS for part in resolved.relative_to(root).parts):
        raise LinkError("Use a project folder, not an internal directory")
    return resolved


def validate_id(value: str, label: str = "task") -> str:
    if not isinstance(value, str) or not ID_PATTERN.fullmatch(value):
        raise LinkError(f"Invalid local {label} ID")
    return value


def create_job_dir() -> Path:
    root = state_root() / "jobs"
    ensure_private_dir(root)
    for _ in range(10):
        folder = root / uuid.uuid4().hex[:12]
        try:
            folder.mkdir(mode=0o700)
            return folder
        except FileExistsError:
            continue
    raise LinkError("Could not allocate a local task directory")


def job_dir(job_id: str) -> Path:
    folder = state_root() / "jobs" / validate_id(job_id)
    if folder.is_symlink() or not (folder / "state.json").is_file():
        raise LinkError("Unknown task in this workspace")
    return folder


def read_state(folder: Path) -> Data:
    path = folder / "state.json"
    data = read_json(path)
    status = data.get("status")
    if status not in TERMINAL_STATUSES:
        try:
            if time.time() - path.stat().st_mtime > STALE_SECONDS:
                data["status"] = "interrupted"
        except OSError:
            pass
    return data


def save_state(folder: Path, data: Data) -> None:
    write_json(folder / "state.json", data)


def save_answer(folder: Path, answer: str) -> None:
    write_json(folder / "result.json", {"answer": answer})


def show_job(folder: Path) -> Data:
    info = read_state(folder)
    if info.get("status") == "done":
        result_path = folder / "result.json"
        if result_path.is_file() and not result_path.is_symlink():
            info["answer"] = read_json(result_path).get("answer", "")
    return info


def _iter_raw_jobs() -> Iterator[Data]:
    root = state_root() / "jobs"
    if not root.is_dir() or root.is_symlink():
        return
    entries: list[tuple[float, Path]] = []
    for path in root.glob("*/state.json"):
        folder = path.parent
        if folder.is_symlink() or not ID_PATTERN.fullmatch(folder.name):
            continue
        try:
            entries.append((path.stat().st_mtime, folder))
        except OSError:
            continue
    entries.sort(key=lambda item: item[0], reverse=True)
    for _, folder in entries:
        try:
            yield read_state(folder)
        except LinkError:
            continue


def list_jobs(limit: int = 15) -> list[Data]:
    jobs: list[Data] = []
    for job in _iter_raw_jobs():
        jobs.append(job)
        if len(jobs) >= limit:
            break
    return jobs


def mail_command(action: str, text: str = "", item_id: str = "") -> Any:
    box = state_root() / "mail"
    if action == "leave":
        if not text.strip() or len(text) > 6000:
            raise LinkError("Message must contain 1 to 6000 characters")
        ensure_private_dir(box)
        token = uuid.uuid4().hex[:12]
        write_json(box / f"{token}.json", {"id": token, "created": utc_now(), "message": text})
        return {"id": token, "status": "stored"}
    if action == "inbox":
        if not box.is_dir() or box.is_symlink():
            return []
        pending: list[tuple[float, Path]] = []
        for path in box.glob("*.json"):
            if path.is_symlink() or not ID_PATTERN.fullmatch(path.stem):
                continue
            if (box / (path.stem + ".seen")).exists():
                continue
            try:
                pending.append((path.stat().st_mtime, path))
            except OSError:
                continue
        pending.sort(key=lambda item: item[0])
        return [read_json(path) for _, path in pending[:10]]
    key = validate_id(item_id, "message")
    message = box / f"{key}.json"
    if not box.is_dir() or box.is_symlink() or not message.is_file() or message.is_symlink():
        raise LinkError("Unknown message")
    write_json(box / f"{key}.seen", {"at": utc_now()})
    return {"id": key, "status": "seen"}


@contextlib.contextmanager
def exclusive_lock(name: str) -> Iterator[None]:
    """Non-blocking process-owned exclusive lock for edit workspaces and sessions."""
    directory = state_root() / "locks"
    ensure_private_dir(directory)
    path = directory / (hashlib.sha256(name.encode("utf-8")).hexdigest() + ".lock")
    if path.is_symlink():
        raise LinkError("Refusing a symlinked lock file")
    with path.open("a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise LinkError("Another task is using this session or edit workspace") from exc
        yield


def desktop_rows(
    session_id: str | None = None, include_titles: bool = False, limit: int = 8
) -> list[Data]:
    """Read recent Antigravity conversation summaries through a read-only SQLite connection."""
    index = Path(
        os.environ.get("ACH_LINK_INDEX")
        or (Path.home() / ".gemini" / "antigravity" / "conversation_summaries.db")
    ).expanduser()
    if not index.is_absolute() or not index.is_file() or index.is_symlink():
        raise LinkError("Desktop conversation index is unavailable")
    required = ["conversation_id", "status", "step_count", "last_modified_time"]
    try:
        connection = sqlite3.connect(index.as_uri() + "?mode=ro", uri=True, timeout=2)
        try:
            connection.execute("PRAGMA query_only=ON")
            connection.row_factory = sqlite3.Row
            columns = {
                row[1] for row in connection.execute("PRAGMA table_info(conversation_summaries)")
            }
            if not set(required) <= columns:
                raise LinkError("Unsupported desktop index format")
            select_columns = list(required)
            select_columns.extend(
                name for name in ("not_fully_idle", "killed", "project_id") if name in columns
            )
            if include_titles and "title" in columns:
                select_columns.append("substr(title, 1, 80) AS title")
            sql = "SELECT " + ", ".join(select_columns) + " FROM conversation_summaries"
            params: tuple[Any, ...] = ()
            if session_id:
                sql += " WHERE conversation_id = ?"
                params = (session_id,)
            sql += " ORDER BY last_modified_time DESC LIMIT ?"
            params = params + (limit,)
            rows = [dict(row) for row in connection.execute(sql, params)]
        finally:
            connection.close()
    except sqlite3.Error as exc:
        raise LinkError("Desktop conversation index is unavailable or locked") from exc
    active: dict[str, list[str]] = {}
    for job in _iter_raw_jobs():
        session = job.get("session")
        if session and job.get("status") not in TERMINAL_STATUSES:
            active.setdefault(str(session), []).append(str(job.get("id", "")))
    for row in rows:
        active_ids = active.get(str(row.get("conversation_id")), [])
        row["active_jobs"] = active_ids
        if active_ids:
            row["index_status"] = row.get("status")
            row["status"] = "BRIDGE_BUSY"
    return rows


def resume_session(session_id: str, project: str | None, own_job: str) -> str | None:
    """Validate that an Antigravity conversation is idle and belongs to the requested project."""
    rows = desktop_rows(session_id, limit=1)
    if not rows:
        raise LinkError("Unknown conversation; no message sent")
    row = rows[0]
    conflicting = [job_id for job_id in row.get("active_jobs", []) if job_id != own_job]
    if conflicting:
        raise LinkError("Another task is using this conversation")
    if (
        row.get("killed") != 0
        or row.get("not_fully_idle") != 0
        or row.get("index_status", row.get("status")) != "CASCADE_RUN_STATUS_IDLE"
    ):
        raise LinkError("Conversation is not confirmed idle")
    linked = any(
        job.get("session") == session_id and job.get("to") == "agy" and job.get("status") == "done"
        for job in _iter_raw_jobs()
    )
    if not linked and not project:
        raise LinkError("Unlinked conversation requires an explicit --project ID")
    current = row.get("project_id")
    if not current or (project and current != project):
        raise LinkError("Project ID is missing or does not match")
    return None if current == "default-cli-project" else str(current)
