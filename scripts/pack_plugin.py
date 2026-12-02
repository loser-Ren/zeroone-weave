# -*- coding: utf-8 -*-
"""把 ``examples/plugins/<id>/`` 打成可导入的渠道插件 zip。

二进制 zip 不进发布集（仓库只带解包目录），需要时现打：

    python scripts/pack_plugin.py examples/plugins/comfyui-local
    python scripts/pack_plugin.py examples/plugins/comfyui-local --out /some/where/pkg.zip

打完会调服务端 ``app/plugin_spec.py`` 的 ``inspect_zip()`` 做一次预检：manifest
不合法、文件类型不允许、包过大都会当场报错，坏包不会交到用户手上。
默认输出到系统临时目录（AGENTS 4.7：临时产物不进工作区）。
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import plugin_spec  # noqa: E402


def collect(folder: Path) -> list[tuple[Path, str]]:
    if not folder.is_dir():
        raise SystemExit(f"插件目录不存在：{folder}")
    rows: list[tuple[Path, str]] = []
    for path in sorted(folder.rglob("*")):
        if not path.is_file():
            continue
        parts = path.relative_to(folder).parts
        if any(part.startswith(".") or part == "__pycache__" for part in parts):
            continue
        rel = path.relative_to(folder).as_posix()
        if path.suffix.lower() not in plugin_spec.ALLOWED_EXT:
            raise SystemExit(f"不允许的文件类型：{rel}")
        rows.append((path, rel))
    if not any(rel == plugin_spec.MANIFEST for _, rel in rows):
        raise SystemExit(f"插件目录缺 {plugin_spec.MANIFEST}")
    if len(rows) > plugin_spec.MAX_ENTRIES:
        raise SystemExit(f"文件过多（上限 {plugin_spec.MAX_ENTRIES}）")
    return rows


def build(folder: Path, out: Path) -> dict:
    rows = collect(folder)
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, rel in rows:
            archive.write(path, rel)
    try:
        _, _, summary = plugin_spec.inspect_zip(out)
    except plugin_spec.PluginError as exc:
        out.unlink(missing_ok=True)
        raise SystemExit(f"包自检没过：{exc}") from exc
    return summary


def main() -> int:
    ap = argparse.ArgumentParser(description="把渠道插件目录打成 zip")
    ap.add_argument("folder", help="插件解包目录，例如 examples/plugins/comfyui-local")
    ap.add_argument("--out", default="", help="输出 zip 路径；不填写系统临时目录")
    args = ap.parse_args()
    folder = Path(args.folder).resolve()
    out = (Path(args.out).resolve() if args.out
           else Path(tempfile.gettempdir()) / f"{folder.name}.zip")
    summary = build(folder, out)
    print(json.dumps({"zip": str(out), **summary}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
