"""Provider CLI discovery, capability probing, command construction and parsing."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from . import roles
from .errors import LinkError

IS_WINDOWS = os.name == "nt"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
TARGETS = ("codex", "agy")
EFFORT_LEVELS = ("none", "low", "medium", "high", "xhigh", "max")
REQUIRED_FLAGS = {
    "codex": ("--sandbox", "--json", "--ephemeral", "--skip-git-repo-check"),
    "agy": ("--sandbox", "--mode", "--output-format", "--disable-slash-commands"),
}
CODEX_BUNDLE_SUBDIR = "Contents/Resources/codex-cli/bin"
HOST_SESSION_VARS = {
    "CODEX_THREAD_ID",
    "CODEX_TURN_ID",
    "CODEX_INTERNAL_ORIGINATOR_OVERRIDE",
    "ANTIGRAVITY_LS_ADDRESS",
    "ANTIGRAVITY_LS_CSRF_TOKEN",
}
CHILD_MARKER = "ACH_LINK_CHILD"
MODEL_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")


def clean_env() -> dict[str, str]:
    """Copy the environment without host session routing variables and mark children."""
    env = {key: value for key, value in os.environ.items() if key.upper() not in HOST_SESSION_VARS}
    env[CHILD_MARKER] = "1"
    return env


def child_env(prefix: list[str]) -> dict[str, str]:
    """Prepend directories of the invoked executables so sibling tools (such as node) resolve."""
    env = clean_env()
    directories: list[str] = []
    for argument in prefix:
        candidate = Path(argument)
        if candidate.is_absolute():
            parent = str(candidate.parent)
            if parent not in directories:
                directories.append(parent)
    if directories:
        existing = env.get("PATH", "")
        env["PATH"] = os.pathsep.join(directories) + (os.pathsep + existing if existing else "")
    return env


def _version_key(name: str) -> tuple[int, ...]:
    match = re.match(r"v(\d+(?:\.\d+)*)", name)
    if not match:
        return ()
    return tuple(int(part) for part in match.group(1).split("."))


def nvm_bin_dirs() -> list[Path]:
    """Return nvm Node bin directories, newest version first."""
    root = Path.home() / ".nvm" / "versions" / "node"
    try:
        versions = [entry for entry in root.iterdir() if entry.is_dir()]
    except OSError:
        return []
    versions.sort(key=lambda entry: _version_key(entry.name), reverse=True)
    return [entry / "bin" for entry in versions]


def _app_roots() -> tuple[Path, ...]:
    return (Path("/Applications"), Path.home() / "Applications")


def _known_dirs(target: str) -> list[Path]:
    """Platform-specific installation locations searched after PATH."""
    home = Path.home()
    if not IS_WINDOWS:
        dirs = [
            home / ".local" / "bin",
            home / ".antigravity" / "bin",
            Path("/opt/homebrew/bin"),
            Path("/usr/local/bin"),
            Path("/usr/bin"),
            home / ".gemini" / "bin",
        ]
        dirs.extend(nvm_bin_dirs())
        if target == "codex":
            for root in _app_roots():
                for app in ("ChatGPT.app", "Codex.app"):
                    dirs.append(root / app / CODEX_BUNDLE_SUBDIR)
        return dirs
    dirs = [home / ".local" / "bin", home / ".antigravity" / "bin"]
    appdata = os.environ.get("APPDATA")
    if appdata:
        dirs.append(Path(appdata) / "npm")
    local = os.environ.get("LOCALAPPDATA")
    if local:
        dirs.extend(
            [
                Path(local) / "Programs" / "Antigravity" / "bin",
                Path(local) / "Antigravity" / "bin",
            ]
        )
    return dirs


def _search_dirs(target: str) -> list[Path]:
    path_dirs: list[Path] = []
    for entry in os.get_exec_path():
        if entry:
            path_dirs.append(Path(entry.strip('"')))
    seen: set[str] = set()
    ordered: list[Path] = []
    for directory in path_dirs + _known_dirs(target):
        key = os.path.normcase(str(directory))
        if key not in seen:
            seen.add(key)
            ordered.append(directory)
    return ordered


def _is_executable(path: Path) -> bool:
    try:
        return path.is_file() and os.access(path, os.X_OK)
    except OSError:
        return False


def find_executable(filename: str, target: str) -> Path | None:
    """Search PATH and platform locations, never the current working directory."""
    cwd = Path.cwd().resolve()
    for directory in _search_dirs(target):
        try:
            if not directory.is_absolute() or directory.resolve() == cwd:
                continue
        except OSError:
            continue
        candidate = directory / filename
        if _is_executable(candidate):
            return candidate
    return None


def _looks_like_node_shim(script: Path) -> bool:
    try:
        with script.open("rb") as handle:
            first_line = handle.readline(128)
    except OSError:
        return False
    return first_line.startswith(b"#!") and re.search(rb"\bnode(?:js)?\b", first_line) is not None


def locate(target: str) -> list[str]:
    """Resolve the command prefix used to invoke a provider CLI."""
    if target not in TARGETS:
        raise LinkError("Unknown provider target")
    env_name = "ACH_LINK_" + target.upper()
    explicit = os.environ.get(env_name, "").strip()
    if explicit:
        path = Path(explicit).expanduser()
        if not path.is_absolute() or not path.is_file():
            raise LinkError(f"{env_name} must name an existing absolute executable path")
    else:
        filename = target + (".exe" if IS_WINDOWS else "")
        path = find_executable(filename, target)
        if path is None and IS_WINDOWS and target == "codex":
            path = find_executable("codex.cmd", target)
        if path is None:
            raise LinkError(f"Install {target} CLI on PATH or set {env_name} to its absolute path")
    if IS_WINDOWS and path.suffix.lower() != ".exe":
        if target == "codex" and path.suffix.lower() in {".cmd", ".js"}:
            script = (
                path
                if path.suffix.lower() == ".js"
                else path.parent / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
            )
            local_node = path.parent / "node.exe"
            node = local_node if local_node.is_file() else find_executable("node.exe", target)
            if node is not None and script.is_file():
                return [str(node), str(script)]
        raise LinkError(f"Set {env_name} to a native .exe or use the Codex npm layout")
    try:
        real = path.resolve(strict=True)
    except OSError as exc:
        raise LinkError(f"{target} executable cannot be resolved") from exc
    if not os.access(real, os.X_OK):
        raise LinkError(f"{target} executable is not runnable")
    if not IS_WINDOWS and _looks_like_node_shim(real):
        sibling = path.parent / "node"
        node = sibling if _is_executable(sibling) else find_executable("node", "codex")
        if node is None:
            raise LinkError(f"Install Node or set {env_name} to a native {target} executable")
        return [str(node), str(path)]
    return [str(path)]


def _run_probe(prefix: list[str], args: list[str], cwd: Path) -> str:
    try:
        completed = subprocess.run(
            prefix + args,
            cwd=cwd,
            env=child_env(prefix),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=12,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise LinkError("Unable to run provider CLI; check its installation") from exc
    if completed.returncode != 0:
        raise LinkError(f"Provider help command failed (exit {completed.returncode})")
    return (completed.stdout + b"\n" + completed.stderr).decode("utf-8", "replace")


def parse_flags(help_text: str) -> set[str]:
    return set(re.findall(r"(?<![\w-])--[a-z][a-z0-9-]*", help_text))


def check_capabilities(target: str, help_text: str) -> dict[str, Any]:
    flags = parse_flags(help_text)
    missing = [flag for flag in REQUIRED_FLAGS[target] if flag not in flags]
    if target == "agy" and "--input-format" not in flags and "--print" not in flags:
        missing.append("--input-format or --print")
    if missing:
        raise LinkError(f"Update {target} CLI; missing required flags: {', '.join(missing)}")
    if target == "codex":
        transport = "stdin"
    elif "--input-format" in flags and "stream-json" in help_text:
        transport = "stream-json"
    else:
        transport = "argv-opt-in"
    return {"flags": flags, "transport": transport}


def probe(target: str, cwd: Path) -> tuple[list[str], dict[str, Any]]:
    prefix = locate(target)
    help_args = ["exec", "--help"] if target == "codex" else ["--help"]
    info = check_capabilities(target, _run_probe(prefix, help_args, cwd))
    info["version"] = "unknown"
    if target == "codex" or "--version" in info["flags"]:
        try:
            version_text = _run_probe(prefix, ["--version"], cwd)
        except LinkError:
            version_text = ""
        match = re.search(r"\b\d+\.\d+(?:\.\d+)?(?:-[A-Za-z0-9.-]+)?\b", version_text)
        if match:
            info["version"] = match.group(0)
    return prefix, info


def describe(target: str, cwd: Path) -> dict[str, Any]:
    try:
        _, info = probe(target, cwd)
    except LinkError as exc:
        return {"ready": False, "error": str(exc)}
    flags = info["flags"]
    result: dict[str, Any] = {
        "ready": info["transport"] != "argv-opt-in",
        "version": info["version"],
        "transport": info["transport"],
        "model": "--model" in flags,
        "effort": ("--config" in flags) if target == "codex" else ("--effort" in flags),
    }
    if target == "codex":
        result["ignore_user_config"] = "--ignore-user-config" in flags
    else:
        result["resume"] = "--conversation" in flags
        result["project"] = "--project" in flags
        if not result["ready"]:
            result["hint"] = (
                "Upgrade agy for streaming stdin, or opt into --allow-argv for non-sensitive prompts"
            )
    return result


def list_models(target: str, cwd: Path) -> dict[str, Any]:
    if target not in TARGETS:
        raise LinkError("Unknown provider target")
    try:
        prefix = locate(target)
    except LinkError as exc:
        return {"provider": target, "available": False, "models": [], "error": str(exc)}
    if target == "codex":
        return {
            "provider": target,
            "available": True,
            "models": [],
            "hint": (
                "Codex CLI does not expose a static model list; pass a slug with --model "
                "or omit --model to use the signed-in default."
            ),
        }
    try:
        completed = subprocess.run(
            prefix + ["models"],
            cwd=cwd,
            env=child_env(prefix),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=15,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {
            "provider": target,
            "available": False,
            "models": [],
            "error": "Unable to run agy models; check installation and sign-in",
        }
    if completed.returncode != 0:
        return {
            "provider": target,
            "available": False,
            "models": [],
            "error": f"agy models failed (exit {completed.returncode})",
        }
    models: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw_line in completed.stdout.decode("utf-8", "replace").splitlines():
        line = raw_line.strip()
        if not line or line.lower().startswith("fetching "):
            continue
        if "\t" in line:
            parts = [part.strip() for part in line.split("\t", 1)]
            model_id, label = parts[0], parts[1]
        else:
            tokens = line.split(None, 1)
            model_id = tokens[0]
            label = tokens[1].strip() if len(tokens) > 1 else model_id
        if MODEL_PATTERN.fullmatch(model_id) and model_id not in seen:
            seen.add(model_id)
            models.append({"id": model_id, "label": label})
    return {"provider": target, "available": True, "models": models}


def build_command(
    target: str, request: dict[str, Any], prefix: list[str], info: dict[str, Any]
) -> tuple[list[str], bytes]:
    """Construct the provider command line and its stdin payload."""
    flags = info["flags"]
    role = str(request.get("role") or "ask")
    edit = bool(request.get("edit"))
    prompt = roles.build_prompt(role, edit, str(request["text"]))
    model = request.get("model")
    effort = request.get("effort")

    if target == "codex":
        command = prefix + [
            "exec",
            "--ephemeral",
            "--skip-git-repo-check",
            "--sandbox",
            "workspace-write" if edit else "read-only",
            "--json",
        ]
        if "--ignore-user-config" in flags:
            command.append("--ignore-user-config")
        if model:
            if "--model" not in flags:
                raise LinkError("Installed codex does not support --model; no task sent")
            command.extend(["--model", str(model)])
        if effort:
            if "--config" not in flags:
                raise LinkError("Installed codex does not support reasoning effort override")
            command.extend(["-c", f"model_reasoning_effort={effort}"])
        return command + ["-"], prompt.encode("utf-8")

    command = prefix + [
        "--sandbox",
        "--mode",
        "accept-edits" if edit else "plan",
        "--disable-slash-commands",
    ]
    if model:
        if "--model" not in flags:
            raise LinkError("Installed agy does not support --model; no task sent")
        command.extend(["--model", str(model)])
    if effort:
        if "--effort" not in flags:
            raise LinkError("Installed agy does not support --effort; no task sent")
        command.extend(["--effort", str(effort)])
    for key, flag in (("project", "--project"), ("session", "--conversation")):
        value = request.get(key)
        if value:
            if flag not in flags:
                raise LinkError(f"Installed agy does not support {flag}; no task sent")
            command.extend([flag, str(value)])
    if "--print-timeout" in flags:
        command.extend(["--print-timeout", f"{int(request['timeout'])}s"])
    if info["transport"] == "stream-json":
        payload = {"event": "user", "message": {"content": [{"type": "text", "text": prompt}]}}
        command.extend(["--input-format", "stream-json", "--output-format", "stream-json"])
        return command, (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    if not request.get("allow_argv") or "--print" not in flags:
        raise LinkError(
            "Upgrade agy for streaming stdin; --allow-argv explicitly exposes the prompt "
            "in local process listings"
        )
    return command + ["--output-format", "json", "--print", prompt], b""


def _json_lines(text: str) -> list[dict[str, Any]]:
    if not text:
        raise LinkError("Provider returned empty output")
    events: list[dict[str, Any]] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise LinkError("Provider returned incompatible output") from exc
        if not isinstance(item, dict):
            raise LinkError("Provider returned incompatible output")
        events.append(item)
    if not events:
        raise LinkError("Provider returned empty output")
    return events


def _parse_agy_object(obj: dict[str, Any]) -> tuple[str, str | None]:
    answer = obj.get("response")
    if obj.get("status") != "SUCCESS" or not isinstance(answer, str) or not answer.strip():
        raise LinkError("Antigravity turn failed or returned no text")
    session = obj.get("conversation_id")
    if session is not None:
        if not isinstance(session, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", session):
            raise LinkError("Antigravity returned an unexpected conversation ID")
    return answer.strip(), session


def parse_response(target: str, raw: bytes) -> tuple[str, str | None]:
    """Parse a provider response, rejecting partial, failed or empty turns."""
    if target not in TARGETS:
        raise LinkError("Unknown provider target")
    try:
        text = raw.decode("utf-8-sig").strip()
    except UnicodeDecodeError as exc:
        raise LinkError("Provider returned undecodable output") from exc
    if target == "agy":
        if text.startswith("{"):
            try:
                single = json.loads(text)
            except json.JSONDecodeError:
                single = None
            if isinstance(single, dict) and "status" in single:
                return _parse_agy_object(single)
        events = _json_lines(text)
        results = [
            event.get("result")
            for event in events
            if event.get("event") == "result"
        ]
        if (
            len(results) != 1
            or events[-1].get("event") != "result"
            or not isinstance(results[0], dict)
        ):
            raise LinkError("Antigravity did not return one complete turn")
        return _parse_agy_object(results[0])
    events = _json_lines(text)
    if any(event.get("type") == "turn.failed" for event in events):
        raise LinkError("Codex turn failed")
    if events[-1].get("type") != "turn.completed":
        raise LinkError("Codex turn did not complete")
    messages: list[str] = []
    for event in events:
        if event.get("type") == "item.completed":
            item = event.get("item")
            if (
                isinstance(item, dict)
                and item.get("type") == "agent_message"
                and isinstance(item.get("text"), str)
            ):
                messages.append(item["text"].strip())
    if not messages or not messages[-1]:
        raise LinkError("Codex returned no final message")
    return messages[-1], None


_FAILURE_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"quota|rate[\s_-]?limit|usage[\s_-]?limit|resource[\s_-]?exhausted", "QUOTA"),
    (r"login required|sign[\s_-]?in|not logged|unauthenticated", "LOGIN"),
    (r"permission denied|access denied", "PERMISSION"),
    (r"model.{0,40}not found|unknown model|unsupported model|invalid model", "UNSUPPORTED_MODEL"),
    (r"unknown flag|unexpected argument", "INCOMPATIBLE_CLI"),
)


def classify_failure(output: bytes) -> str:
    """Map provider failure output to a non-sensitive error code."""
    text = output.decode("utf-8", "replace")
    for pattern, code in _FAILURE_PATTERNS:
        if re.search(pattern, text, re.I):
            return code
    return ""
