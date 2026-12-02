# -*- coding: utf-8 -*-
"""把工作流模板里的真实模型文件名换成占位符（开源发布前的一次性数据迁移）。

为什么要做
----------
仓库要开源，模板里写着 `minimax_h3_hybrid_..._int8.safetensors` 这种名字，等于把私有
权重线索一起发出去（AGENTS.md 2.2 / 2.4）。替换成占位符后，本机靠 `.env` 里的
`SIMPLE_MODEL_MAP` 还原，生成链路行为不变。

替换规则
--------
- 同一份真实文件名在全仓库只对应一个占位符（`.json` 与 `.config.json` 一致，
  否则 `locked` 校验会失败）。
- 占位符按角色编号：`model-unet-1.safetensors` / `model-vae-2.safetensors` …
  已存在的三个占位符（`h3-base-model` 等）原样保留。
- 只动 `workflows/canvas/` 下的文件；其它层不入库，不处理。

用法
----
    python scripts/placeholderize_workflows.py            # 预览（默认，不写盘）
    python scripts/placeholderize_workflows.py --apply     # 真的改，并打印 .env 片段
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
TARGET_DIR = ROOT / "workflows" / "canvas"

MODEL_KEYS = {
    "unet_name", "ckpt_name", "lora_name", "clip_name", "vae_name", "model_name",
    "control_net_name", "style_model_name", "clip_name1", "clip_name2",
}
ROLE_BY_KEY = {
    "unet_name": "unet",
    "ckpt_name": "ckpt",
    "lora_name": "lora",
    "clip_name": "clip",
    "clip_name1": "clip",
    "clip_name2": "clip",
    "vae_name": "vae",
    "model_name": "model",
    "control_net_name": "controlnet",
    "style_model_name": "style",
}
KEEP_PLACEHOLDERS = {
    "h3-base-model.safetensors",
    "h3-single-unit-model.safetensors",
    "h3-text-encoder.safetensors",
}
MODEL_EXT_RX = re.compile(r"\.(?:safetensors|ckpt|pt|pth|bin|gguf|onnx)$", re.I)
ROLE_RX = re.compile(r"(unet|vae|clip|lora|ckpt|text_encoder)", re.I)


def guess_role(name: str) -> str:
    hit = ROLE_RX.search(name)
    return hit.group(1).lower() if hit else "weights"


def collect(paths: list[pathlib.Path]) -> dict[str, str]:
    """扫出「真实文件名 -> 角色」，角色只用来给占位符起名。"""
    roles: dict[str, str] = {}

    def remember(value: str, role: str) -> None:
        if value in KEEP_PLACEHOLDERS or value.startswith("model-"):
            return
        if len(value) > 200:
            return
        # 子目录形式要整体替换：只换 basename 会留下 Qwen\model-... 这种仍带私有线索的路径。
        roles.setdefault(value, role)

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key in MODEL_KEYS and isinstance(value, str):
                    remember(value, ROLE_BY_KEY.get(key) or guess_role(value))
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, str) and MODEL_EXT_RX.search(node):
            remember(node, guess_role(node))

    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        walk(data)
    return roles


def _dir_slug(real: str) -> str:
    """子目录只进占位符命名，不进模型键；保证两个目录里的同名权重不共用占位符。"""
    parts = re.split(r"[\\/]+", real)
    if len(parts) <= 1:
        return ""
    slug = re.sub(r"[^a-z0-9]+", "-", "-".join(parts[:-1]).lower()).strip("-")[:28]
    return slug.strip("-") or "dir"


def build_mapping(roles: dict[str, str]) -> dict[str, str]:
    """占位符保留原扩展名：有的 loader 按后缀判断加载方式，改扩展名会真的跑不起来。

    带目录的真实键映射到“目录名 + 序号”的占位符，避免 Qwen\a.safetensors 与
    a.safetensors 被压成同一个占位符后无法区分。"""
    counters: dict[tuple[str, str], int] = {}
    mapping: dict[str, str] = {}
    for real in sorted(roles):
        role = roles[real]
        dir_slug = _dir_slug(real)
        token = (role, dir_slug)
        counters[token] = counters.get(token, 0) + 1
        ext = MODEL_EXT_RX.search(real)
        suffix = ext.group(0).lower() if ext else ".safetensors"
        stem = f"model-{role}-{counters[token]}{suffix}"
        if dir_slug:
            stem = f"model-{role}-{dir_slug}-{counters[token]}{suffix}"
        mapping[real] = stem
    return mapping


def rewrite(path: pathlib.Path, mapping: dict[str, str], apply: bool) -> int:
    text = path.read_text(encoding="utf-8")
    original = text
    for real, placeholder in sorted(mapping.items(), key=lambda kv: -len(kv[0])):
        text = text.replace(json.dumps(real, ensure_ascii=False)[1:-1],
                        json.dumps(placeholder, ensure_ascii=False)[1:-1])
    if text == original:
        return 0
    if apply:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="工作流模型文件名 → 占位符（发布前迁移）")
    parser.add_argument("--apply", action="store_true", help="真的写盘（默认只预览）")
    args = parser.parse_args()

    paths = sorted(TARGET_DIR.glob("*.json"))
    if not paths:
        print(f"没找到模板：{TARGET_DIR}")
        return 1

    roles = collect(paths)
    mapping = build_mapping(roles)
    print(f"扫描 {len(paths)} 个模板，发现 {len(mapping)} 个真实模型文件名")
    for real, placeholder in list(mapping.items())[:10]:
        print(f"  {real[:70]}  ->  {placeholder}")
    if len(mapping) > 10:
        print(f"  …还有 {len(mapping) - 10} 个")

    changed = sum(rewrite(path, mapping, args.apply) for path in paths)
    print(f"{'已改写' if args.apply else '将改写'} {changed} 个文件")

    if mapping:
        # workflow_models.mapping() 的契约是 {占位符: 真实文件}；
        # rewrite 用的是反向表 {真实文件: 占位符}，输出给 .env 前必须反转回来。
        env_mapping = {placeholder: real for real, placeholder in mapping.items()}
        payload = json.dumps(env_mapping, ensure_ascii=False, separators=(",", ":"))
        print("\n本机 .env 需要补这一行（不入库），否则提交生成会报「占位符没有映射」：")
        print(f"SIMPLE_MODEL_MAP={payload}")
    if not args.apply:
        print("\n这是预览。确认无误后加 --apply 再跑一次。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
