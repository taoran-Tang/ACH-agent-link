"""Build deterministic source and skill archives from an explicit file list."""

from __future__ import annotations

import hashlib
import os
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from install import FILES  # noqa: E402

SOURCE = (
    *FILES,
    ".github/workflows/ci.yml",
    ".gitattributes",
    ".gitignore",
    "CHANGELOG.md",
    "README.md",
    "SECURITY.md",
    "install.py",
    "pyproject.toml",
    "tests/fake_cli.py",
    "tests/test_agentlink.py",
    "tools/package.py",
)
PRIVATE_MARKERS = (
    r"(?i)(?:[a-z]:[\\/](?:users|tools|projects)[\\/]|/(?:Users|home)/[^/\s]+/)",
    r"(?i)-----BEGIN [A-Z ]*PRIVATE KEY-----|(?:sk-|ghp_|github_pat_)[a-zA-Z0-9_-]{20,}",
    r"(?i)\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}-[0-9a-f]{12}\b",
)


def _content(name: str) -> bytes:
    path = ROOT / name
    if path.is_symlink() or path.resolve() != path or not path.is_file():
        raise ValueError("Not a regular release file: " + name)
    text = path.read_text(encoding="utf-8")
    for expression in PRIVATE_MARKERS:
        if re.search(expression, text):
            raise ValueError("Review private data before packaging: " + name)
    return text.encode("utf-8")


def _archive(target: Path, names: tuple[str, ...], files: dict[str, bytes]) -> str:
    if os.path.lexists(target):
        raise FileExistsError(target)
    expected = {"agent-link/" + name: files[name] for name in sorted(names)}
    with zipfile.ZipFile(target, "x") as archive:
        for name, data in expected.items():
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    with zipfile.ZipFile(target) as verify:
        if verify.namelist() != list(expected):
            raise ValueError("Archive member verification failed")
        for name, data in expected.items():
            if verify.read(name) != data:
                raise ValueError("Archive content verification failed")
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    return f"{digest}  {target.name}"


def main() -> int:
    version_match = re.search(
        r'^__version__ = "([A-Za-z0-9.-]+)"',
        (ROOT / "agentlink" / "__init__.py").read_text(encoding="utf-8"),
        re.M,
    )
    if not version_match:
        raise ValueError("Missing version in agentlink/__init__.py")
    version = version_match.group(1)
    files = {name: _content(name) for name in SOURCE}
    destination = ROOT / "dist" / version
    if destination.exists():
        raise FileExistsError(f"Move the previous build first: {destination}")
    destination.mkdir(parents=True)
    lines = [
        _archive(destination / f"agent-link-source-{version}.zip", SOURCE, files),
        _archive(destination / f"agent-link-skill-{version}.zip", FILES, files),
    ]
    checksum_file = destination / "SHA256SUMS"
    with checksum_file.open("x", encoding="ascii", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
