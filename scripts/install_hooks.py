#!/usr/bin/env python
"""启用仓库自带的 git hooks（`.githooks/`）。

    python scripts/install_hooks.py

`core.hooksPath` 是本地配置，不随仓库走 —— 新 clone 之后必须跑一次，
否则 `.githooks/` 只是几个没人调用的文件，master 分支保护形同虚设。

装了之后：
  · 在 master / main 上直接 commit 会被拒绝（先开分支）
  · 把非合并提交推向 master 会被拒绝（先合并）

绕过（只给热修留出口）：
  · ALLOW_MASTER_COMMIT=1 git commit ...
  · ALLOW_MASTER_PUSH=1 git push ...

约定原文见 AGENTS.md「2.8 分支与提交」。
"""
from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOKS_DIR = ROOT / ".githooks"
REQUIRED = ("pre-commit", "pre-push")


def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


def main() -> int:
    if not (ROOT / ".git").exists():
        print("当前目录不是 git 仓库（找不到 .git）", file=sys.stderr)
        return 1
    if not HOOKS_DIR.is_dir():
        print(f"找不到 {HOOKS_DIR}", file=sys.stderr)
        return 1

    missing = [name for name in REQUIRED if not (HOOKS_DIR / name).is_file()]
    if missing:
        print(f"hook 文件缺失：{', '.join(missing)}", file=sys.stderr)
        return 1

    # Windows 上可执行位对 Git 无意义（Git 自己会忽略），POSIX 上必须有。
    if os.name == "posix":
        for name in REQUIRED:
            path = HOOKS_DIR / name
            mode = path.stat().st_mode
            path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    done = git("config", "core.hooksPath", ".githooks")
    if done.returncode != 0:
        print(f"设置 core.hooksPath 失败：{done.stderr.strip()}", file=sys.stderr)
        return 1

    current = git("config", "--get", "core.hooksPath").stdout.strip()
    print(f"core.hooksPath = {current}")
    for name in REQUIRED:
        print(f"  已启用 .githooks/{name}")
    print()
    print("现在在 master 上直接提交会被拒绝；先开分支再合并，见 AGENTS.md 2.8。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
