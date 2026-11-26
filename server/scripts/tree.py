#!/usr/bin/env python3
"""生成项目文件树（用于报告，跳过依赖与产物目录）。

用法：python scripts/tree.py [depth]
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {
    ".venv",
    "node_modules",
    "dist",
    "__pycache__",
    ".pytest_cache",
    ".run",
    "data",
    ".git",
    ".mypy_cache",
    ".ruff_cache",
}


def walk(directory: Path, prefix: str, depth: int, max_depth: int) -> list[str]:
    """递归渲染目录树（只保留目录结构与文件名）。"""
    if depth > max_depth:
        return []
    entries = sorted(
        (child for child in directory.iterdir() if child.name not in SKIP_DIRS),
        key=lambda item: (item.is_file(), item.name),
    )
    lines: list[str] = []
    for index, child in enumerate(entries):
        last = index == len(entries) - 1
        connector = "└── " if last else "├── "
        lines.append(f"{prefix}{connector}{child.name}{'/' if child.is_dir() else ''}")
        if child.is_dir():
            extension = "    " if last else "│   "
            lines.extend(walk(child, prefix + extension, depth + 1, max_depth))
    return lines


def main() -> None:
    max_depth = int(sys.argv[1]) if len(sys.argv) > 1 else 3
    print(f"{ROOT.name}/")
    for line in walk(ROOT, "", 1, max_depth):
        print(line)


if __name__ == "__main__":
    main()
