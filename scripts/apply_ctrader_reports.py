#!/usr/bin/env python3
"""Copy a publish artifact into reports/forex/ctrader (used by forex-ctrader-publish.yml).

Artifact layout: files/... (relative to the reports directory), optional delete.txt (one relative path per
line) and body.md. Only known report names are accepted and every file must be valid JSON; otherwise nothing
is changed.
"""

import json
import re
import sys
from pathlib import Path

_BROKER = r"[a-z0-9][a-z0-9_-]{0,31}"
_SYMBOL_FILE = rf"(?:audit|repair|no_bars)/{_BROKER}/[A-Za-z0-9_][A-Za-z0-9._-]*\.json"
WRITABLE = re.compile(rf"{_SYMBOL_FILE}|(?:coverage_)?{_BROKER}\.json")
DELETABLE = re.compile(rf"audit/{_BROKER}/[A-Za-z0-9_][A-Za-z0-9._-]*\.json")
MAX_BYTES = 90 * 1024 * 1024  # GitHub rejects files of 100 MB


def apply(artifact: Path, reports: Path) -> tuple[int, int]:
    """Return (files written, files deleted). Raises ValueError before any change."""
    root = artifact / "files"
    contents: dict[str, bytes] = {}
    for path in sorted(p for p in root.rglob("*") if not p.is_dir()) if root.exists() else []:
        name = path.relative_to(root).as_posix()
        if path.is_symlink() or not WRITABLE.fullmatch(name):
            raise ValueError(f"unexpected report path: {name}")
        data = path.read_bytes()
        if len(data) > MAX_BYTES:
            raise ValueError(f"report too large for GitHub: {name}")
        json.loads(data)
        contents[name] = data
    listed = artifact / "delete.txt"
    deletions = [line for line in listed.read_text(encoding="utf-8").splitlines() if line] if listed.exists() else []
    for name in deletions:
        if not DELETABLE.fullmatch(name) or name in contents:
            raise ValueError(f"unexpected deletion: {name}")
    for name, data in contents.items():
        target = reports / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    removed = 0
    for name in deletions:
        target = reports / name
        if target.exists():
            target.unlink()
            removed += 1
    return len(contents), removed


if __name__ == "__main__":
    written, deleted = apply(Path(sys.argv[1]), Path(sys.argv[2]))
    print(f"reports written={written} deleted={deleted}")
