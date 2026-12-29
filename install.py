"""Install the agent-link skill into one shared project directory."""

from __future__ import annotations

import argparse
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent
FILES = (
    "SKILL.md",
    "LICENSE",
    "agents/openai.yaml",
    "bin/agent_link.py",
    "agentlink/__init__.py",
    "agentlink/cli.py",
    "agentlink/errors.py",
    "agentlink/providers.py",
    "agentlink/roles.py",
    "agentlink/runner.py",
    "agentlink/store.py",
)


def _is_link(path: Path) -> bool:
    return path.is_symlink() or bool(
        getattr(path.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def install(workspace: Path, check: bool = False) -> Path:
    """Copy the explicit skill files into <workspace>/.agents/skills/agent-link."""
    try:
        folder = workspace.expanduser().resolve(strict=True)
    except OSError as exc:
        raise ValueError("Workspace must be an existing project directory") from exc
    if not folder.is_dir() or folder == Path(folder.anchor) or folder == Path.home().resolve():
        raise ValueError("Select an existing project, not the home directory or filesystem root")
    for part in (".agents", "skills"):
        folder = folder / part
        if not check:
            folder.mkdir(exist_ok=True)
        if not folder.is_dir() or _is_link(folder):
            raise ValueError("Refusing an absent or linked skill directory")
    destination = folder / "agent-link"
    for item in FILES:
        source = BASE / item
        if not source.is_file() or _is_link(source) or not source.resolve().is_relative_to(BASE):
            raise ValueError("Invalid package file: " + item)
    if destination.exists() or destination.is_symlink():
        if _is_link(destination) or not destination.is_dir():
            raise ValueError("Destination is not a regular directory")
        for item in FILES:
            target = destination / item
            if (
                not target.is_file()
                or _is_link(target)
                or not target.resolve().is_relative_to(destination)
                or target.read_bytes() != (BASE / item).read_bytes()
            ):
                raise ValueError("Another installation exists; back it up and remove it first")
        return destination
    if check:
        raise ValueError("Skill is not installed")
    with tempfile.TemporaryDirectory(prefix=".install-", dir=folder) as stage:
        staged = Path(stage) / "agent-link"
        for item in FILES:
            target = staged / item
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(BASE / item, target)
        if os.path.lexists(destination):
            raise ValueError("Destination appeared during installation")
        staged.rename(destination)
    return destination


if __name__ == "__main__":
    if sys.version_info < (3, 10):
        sys.exit(
            "ACH-agent-link requires Python 3.10+ (found "
            f"{sys.version_info.major}.{sys.version_info.minor}). "
            "On macOS install a newer interpreter with `brew install python@3.12` or "
            "`uv python install 3.12`, then rerun with `python3.12`."
        )
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True, type=Path)
    parser.add_argument("--check", action="store_true", help="Verify without writing")
    arguments = parser.parse_args()
    try:
        installed = install(arguments.workspace, arguments.check)
    except (OSError, ValueError) as exc:
        sys.exit(f"Installation stopped: {exc}")
    print(f"Agent Link installed: {installed}")
    print(f'Next: "{sys.executable}" "{installed / "bin" / "agent_link.py"}" doctor')
