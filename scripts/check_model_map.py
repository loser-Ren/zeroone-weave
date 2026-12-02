# -*- coding: utf-8 -*-
"""模型映射体检：SIMPLE_MODEL_MAP 里写的文件名，ComfyUI 真的认吗？

为什么需要这个脚本：占位符机制只保证「`model-lora-krea2-1.safetensors` 有没有被映射」，
管不了「映射过去的那个名字对不对」。名字写错（目录名改了、复制时编码坏了变成 U+FFFD、
少了子目录前缀、大小写不一致）时，占位符检查全绿，一路跑到 ComfyUI 才回一句
`Value not in list` —— 用户看到的是一句 ComfyUI 的校验错误，看不出是配置的问题。

做法：把 `SIMPLE_MODEL_MAP` 的每个目标值，和 ComfyUI `/object_info` 里**所有文件型
枚举输入**（`.safetensors` / `.pth` / `.ckpt` / `.gguf` …）的候选并集比一遍。
不预设「哪个文件该进哪个节点」——那本身就是配置要回答的问题；这里只回答
「这个名字 ComfyUI 认不认」。零第三方依赖。

判定分三档：命中 / 提交前会自动对齐 / 真的对不上。中间那档是「同一个文件的不同写法」
（`Qwen\\x` ↔ `Qwen/x`、多一层或少一层子目录）：提交时 `normalize_to_pool` 会按候选
清单改过去，所以不算跑不起来 —— 不分开的话，云端机器上每条 Windows 写法都会被报成
「工具跑不起来」，用户照着改反而改坏本来就对的条目。
接 --endpoint 时按提交口径叠加通配项 `"*"` 与端点表（本机不吃通配；端点表的键可以写
本机真实文件名，提交前会反查回占位符），见 AGENTS §17.12。

用法：
    python scripts/check_model_map.py            # 体检（有问题退出码 1）
    python scripts/check_model_map.py --json     # 机器可读（接 CI / 别处消费）
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"

MODEL_EXT = (".safetensors", ".pth", ".pt", ".ckpt", ".bin", ".gguf", ".onnx", ".sft")
BAD_CHARS = "\ufffd"

# .env 里单个变量名 → 它对应的占位符（与 app/workflow_models.PLACEHOLDERS 对齐）
ENV_PLACEHOLDER = {
    "SIMPLE_MODEL_H3_UNET": "h3-base-model.safetensors",
    "SIMPLE_MODEL_H3_UNET_SINGLE": "h3-single-unit-model.safetensors",
    "SIMPLE_MODEL_H3_TEXT_ENCODER": "h3-text-encoder.safetensors",
}


def base_url() -> str:
    if os.environ.get("SIMPLE_COMFY_URL"):
        return os.environ["SIMPLE_COMFY_URL"].rstrip("/")
    try:
        sys.path.insert(0, str(ROOT))
        from app import config  # noqa: WPS433  延迟导入：只读 .env，不启服务

        return str(config.env("COMFY_URL") or "http://127.0.0.1:8188").rstrip("/")
    except Exception:  # noqa: BLE001
        return "http://127.0.0.1:8188"


def read_env() -> dict[str, str]:
    """读 .env（必须是 UTF-8）。只做「键=值」的朴素解析，注释与空行跳过。

    读两份、后读的不覆盖先读的：仓库根（开发用法）与数据根（安装版唯一可写、
    升级冲不掉）。桌面版把 `SIMPLE_HOME` 指到用户数据目录，用户就是在那里写
    `SIMPLE_MODEL_MAP` 的——只读仓库根会得出「什么都没配」的错误结论。
    """
    values: dict[str, str] = {}
    files = [ENV_FILE]
    home = (os.environ.get("SIMPLE_HOME") or "").strip()
    if home:
        extra = Path(home).expanduser() / ".env"
        if extra != ENV_FILE:
            files.append(extra)
    for path in files:
        values.update(_read_one(path, strict=path == ENV_FILE))
    return values


def _read_one(path: Path, strict: bool) -> dict[str, str]:
    if not path.exists():
        return {}
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        if not strict:
            print("× %s 不是 UTF-8：%s" % (path, exc))
            return {}
        print("× .env 不是 UTF-8：%s" % exc)
        print("  Windows 下用 PowerShell 的 > / Out-File 写文件常会变成 UTF-16；"
              "用编辑器的「UTF-8 无 BOM」重存一次。")
        sys.exit(1)
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        out[key.strip()] = value.strip().strip('"').strip("'")
    return out


def default_map() -> dict[str, str]:
    """随包默认映射（`workflows/_spec/model_map.default.json`）。"""
    path = ROOT / "workflows/_spec/model_map.default.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    entries = (raw or {}).get("entries") or {}
    return {str(k): str((v or {}).get("file") or "").strip()
            for k, v in entries.items() if isinstance(v, dict) and (v.get("file") or "").strip()}


def model_map(env: dict[str, str]) -> dict[str, str]:
    """当前生效的占位符 → 真实文件名。优先级与 app/workflow_models.mapping 一致。"""
    merged: dict[str, str] = dict(default_map())
    raw = env.get("SIMPLE_MODEL_MAP") or ""
    if raw:
        try:
            extra = json.loads(raw)
        except json.JSONDecodeError as exc:
            print("× SIMPLE_MODEL_MAP 不是合法 JSON：%s" % exc)
            sys.exit(1)
        if isinstance(extra, dict):
            merged.update({str(k): str(v) for k, v in extra.items()})
    for key, placeholder in ENV_PLACEHOLDER.items():
        real = (env.get(key) or "").strip()
        if real:
            merged[placeholder] = real
    return merged


def file_options(base: str) -> tuple[dict[str, list[str]], str]:
    """从 /object_info 里捞出所有「文件型枚举」输入：{类名.输入名: [候选...]}。"""
    with urllib.request.urlopen("%s/object_info" % base, timeout=180) as resp:
        data = json.load(resp)
    found: dict[str, list[str]] = {}
    for cls, meta in data.items():
        if not isinstance(meta, dict):
            continue
        for section in ("required", "optional"):
            inputs = ((meta.get("input") or {}).get(section) or {})
            if not isinstance(inputs, dict):
                continue
            for name, spec in inputs.items():
                options = None
                if isinstance(spec, (list, tuple)) and spec:
                    head = spec[0]
                    if isinstance(head, list):
                        options = head
                    elif head == "COMBO" and len(spec) > 1 and isinstance(spec[1], dict):
                        options = spec[1].get("options")
                if not isinstance(options, list) or not options:
                    continue
                strings = [str(x) for x in options if isinstance(x, str)]
                if strings and any(s.lower().endswith(MODEL_EXT) for s in strings):
                    found["%s.%s" % (cls, name)] = strings
    return found, str(data.get("system", "") or "")


def family(value: str) -> str:
    """文件名家族：krea2_turbo_int8 → krea2，qwen3vl_4b_fp8 → qwen3vl。

    只用来**收窄**「最接近的是」的候选范围：以前在全池子里做相似度匹配，
    云端只有 H3 模型时会把 `krea2_turbo` 说成「最接近 minimax_h3_ref2va」——
    等于骗人去改一个根本不存在的对应关系。同一家族都没有，就干脆不说。
    """
    leaf = re.split(r"[\\/]", value)[-1].lower()
    stem = os.path.splitext(leaf)[0]
    return stem.split("_")[0].split("-")[0]


def aligned(value: str, pool: list[str]) -> str:
    """提交时会被自动对齐成的写法；对齐不到返回空串。

    与 `app/workflow_models.pick` 同一个口径，也和提交前的 `normalize_to_pool` 同一层：
    跑在 Linux 上的云端 ComfyUI 不认 Windows 的 `Qwen\\x.safetensors`（反斜杠在那边
    只是普通字符），子目录也可能比这边少一层。末段名在本池子里唯一命中时，提交前会
    自动改成那一条 —— 所以这种条目**不是**「跑不起来」，只是写法不同。
    同名多目录时不猜（猜错等于静默跑另一个文件），照旧报出来。
    """
    leaf = re.split(r"[\\/]", value)[-1].lower()
    same = [o for o in pool if re.split(r"[\\/]", o)[-1].lower() == leaf]
    if len(same) == 1:
        return same[0]
    if len(same) < 2:
        return ""
    parent = [p.lower() for p in re.split(r"[\\/]", value)[:-1] if p]
    hits = [o for o in same
            if parent and [p.lower() for p in re.split(r"[\\/]", o)[:-1]][-len(parent):] == parent]
    return hits[0] if len(hits) == 1 else ""


def guess(value: str, pool: list[str]) -> str:
    """最接近的候选：只在同一文件家族里找；找不到就返回空串。"""
    fam = family(value)
    if not fam:
        return ""
    ext = os.path.splitext(value)[1].lower()
    kin = [o for o in pool if family(o) == fam]
    same_ext = [o for o in kin if os.path.splitext(o)[1].lower() == ext]
    leaves = {o: re.split(r"[\\/]", o)[-1] for o in (same_ext or kin)}
    leaf = re.split(r"[\\/]", value)[-1]
    near = difflib.get_close_matches(leaf, list(leaves.values()), n=1, cutoff=0.6)
    if not near:
        return ""
    for full, name in leaves.items():
        if name == near[0]:
            return full
    return ""


def used_by_catalog(placeholders: set[str]) -> set[str]:
    """哪些占位符被「生成目录里真能选的工具」用到。

    只算目录里登记的工作流：画布下拉里能选到的工具跑不起来才算阻塞；
    `workflows/canvas` 下没登记的（旧的、示例的）缺文件只是脏，不算挡路。
    """
    used: set[str] = set()
    names: set[str] = set()
    try:
        sys.path.insert(0, str(ROOT))
        from app import gen_catalog  # noqa: WPS433

        def walk(node):
            if isinstance(node, dict):
                for key, value in node.items():
                    if key == "workflow" and isinstance(value, str):
                        names.add(value)
                    else:
                        walk(value)
            elif isinstance(node, list):
                for item in node:
                    walk(item)

        walk(getattr(gen_catalog, "CATALOG", None) or [])
    except Exception:  # noqa: BLE001  目录读不到就退回「全部 canvas 工作流都算」
        names = set()
    folder = ROOT / "workflows"
    if not names:
        targets = [p for p in (folder / "canvas").glob("*.json") if not p.name.endswith(".config.json")]
    else:
        targets = []
        for name in names:
            path = folder / name
            if path.is_file() and not path.name.endswith(".config.json"):
                targets.append(path)
    for path in targets:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for placeholder in placeholders:
            if placeholder in text:
                used.add(placeholder)
    return used


def endpoints() -> dict[str, dict]:
    """执行端点清单：{endpoint_id: {url, label, plugin}}。

    从 data/channel_execution/*.json 里读 —— 那就是运行时用的同一份配置，
    不再让体检脚本自己猜云端地址。
    """
    found: dict[str, dict] = {}
    folder = ROOT / "data" / "channel_execution"
    if not folder.is_dir():
        return found
    for path in sorted(folder.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        rows = data.get("endpoints") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            eid = str(row.get("id") or "").strip()
            url = str(row.get("url") or "").strip()
            if eid and url:
                found[eid] = {"url": url, "label": str(row.get("label") or url),
                              "plugin": path.stem}
    return found


def endpoint_table(endpoint_id: str) -> dict[str, str]:
    """端点专属改名表（data/model_maps.json），与 app/model_maps.py 同一个文件。"""
    if not endpoint_id:
        return {}
    path = ROOT / "data" / "model_maps.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    rows = ((data.get("endpoints") or {}).get(endpoint_id) or {})
    if not isinstance(rows, dict):
        return {}
    return {str(k): str(v) for k, v in rows.items() if str(v).strip()}


def is_local_url(url: str) -> bool:
    """回环地址算本机：口径同 app/channels.is_local_url（本机端点不吃通配表）。"""
    host = (urllib.parse.urlsplit(str(url or "")).hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "::1", "0.0.0.0", "[::1]")


def merged_mapping(mapping: dict[str, str], endpoint_id: str, local: bool) -> dict:
    """全局表 → 通配项 `"*"` → 该端点自己的表，口径与提交时的 `relocalize` 一致。

    两个坑，不按提交口径来体检就会给假结论：
    - 端点表的键可以写成**本机真实文件名**（提交前按「真实名 → 占位符」反查），
      只按占位符合并等于让这类条目在体检里完全失效。
    - 通配项只给云机：本机套过来会把 `A\\x.safetensors` 改成 `A/x.safetensors`，
      而本机 ComfyUI 只认前者。
    """
    out = dict(mapping)
    endpoints = {}
    path = ROOT / "data" / "model_maps.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        endpoints = data.get("endpoints") or {}
    except (OSError, json.JSONDecodeError):
        endpoints = {}
    layers = []
    if not local:
        layers.append(endpoints.get("*") or {})
    layers.append(endpoints.get(endpoint_id) or {})
    for table in layers:
        if not isinstance(table, dict):
            continue
        back = {v: k for k, v in out.items()}
        for key, val in table.items():
            val = str(val or "").strip()
            if not val:
                continue
            key = str(key or "").strip()
            if key in out or not back.get(key):
                out[key] = val
            else:
                out[back[key]] = val
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="校验模型映射指向的文件在 ComfyUI 里存在")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--verbose", action="store_true", help="把通过的条目也列出来")
    parser.add_argument("--endpoint", default="",
                        help="只体检某个执行端点（id，见 --list），会用它自己的地址与改名表")
    parser.add_argument("--base", default="", help="直接指定 ComfyUI 地址，覆盖 .env / 端点")
    parser.add_argument("--list", action="store_true", help="列出配置里的执行端点")
    args = parser.parse_args()

    known = endpoints()
    if args.list:
        if not known:
            print("· 还没有执行端点（data/channel_execution 为空）")
        for eid, row in sorted(known.items()):
            print("  %-18s %-34s %s" % (eid, row["url"], row["label"]))
        return 0

    env = read_env()
    mapping = model_map(env)
    label = ""
    endpoint_id = args.endpoint.strip()
    if endpoint_id:
        row = known.get(endpoint_id)
        if not row:
            print("× 没有这个执行端点：%s（用 --list 看可用的）" % endpoint_id)
            return 2
        label = row["label"]
        # 端点表覆盖全局表：云端那台机器的名字跟本机不是一回事（通配项只给云机）
        mapping = merged_mapping(mapping, endpoint_id, is_local_url(row["url"]))
    if not mapping:
        print("· 没有模型映射（.env 里 SIMPLE_MODEL_MAP 为空）："
              "占位符会在提交前被拦下，这里无事可做")
        return 0

    base = (args.base or (known.get(endpoint_id, {}) or {}).get("url") or base_url()).rstrip("/")
    try:
        options, _system = file_options(base)
    except urllib.error.HTTPError as exc:
        print("× ComfyUI 拒绝 /object_info：%s" % exc)
        return 2
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        print("× 连不上 ComfyUI（%s）：%s" % (base, exc))
        print("  先确认 ComfyUI 起来了（默认 8188），或用 SIMPLE_COMFY_URL 指过去。")
        return 2

    pool: list[str] = []
    for rows in options.values():
        for item in rows:
            if item not in pool:
                pool.append(item)

    report: dict = {"base": base, "mapped": len(mapping), "pool": len(pool),
                    "inputs": len(options), "ok": [], "aligned": [], "bad": []}
    used = used_by_catalog(set(mapping))
    for placeholder, real in sorted(mapping.items()):
        item = {"placeholder": placeholder, "value": real,
                "in_catalog": placeholder in used}
        if BAD_CHARS in real:
            item["reason"] = "文件名里混进了 U+FFFD（编码坏了，原字已经丢了）"
            item["hint"] = guess(real.replace(BAD_CHARS, ""), pool)
            report["bad"].append(item)
        elif real in pool:
            report["ok"].append(item)
        else:
            # 同名文件只是写法不同（分隔符 / 子目录层数）：提交前会自动对齐，不算问题。
            # 不这么分档的话，云端机器上每条 `Qwen\x` 都会被报成「工具跑不起来」，
            # 用户照着「改 name」去配，改出来的反而是本来就对的条目。
            fixed = aligned(real, pool)
            if fixed:
                item["aligned_to"] = fixed
                item["reason"] = "提交前会按候选清单自动对齐成 %s（同一个文件的不同写法）" % fixed
                report["aligned"].append(item)
            else:
                item["reason"] = "ComfyUI 的候选清单里没有这个文件"
                item["hint"] = guess(real, pool)
                report["bad"].append(item)

    blockers = [i for i in report["bad"] if i["in_catalog"]]

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
    else:
        print("· 映射 %d 条 / ComfyUI %s（%d 个文件型输入，%d 个候选文件）"
              % (report["mapped"], base, report["inputs"], report["pool"]))
        if endpoint_id:
            print("  执行端：%s  %s" % (endpoint_id, label))
        if args.verbose:
            for item in report["ok"]:
                print("  ✓ %-34s %s" % (item["placeholder"], item["value"]))
        for item in report["aligned"]:
            print("  ~ %-34s %s" % (item["placeholder"], item["value"]))
            print("       %s" % item["reason"])
        for item in report["bad"]:
            mark = "×" if item["in_catalog"] else "·"
            tag = "" if item["in_catalog"] else "（生成目录里没有工具用它，属陈旧条目）"
            print("  %s %-34s %s%s" % (mark, item["placeholder"], item["value"], tag))
            print("       %s" % item["reason"])
            if item.get("hint"):
                print("       → 最接近的是：%s" % item["hint"])
        print("")
        print("结论：%d 条通过，%d 条提交时自动对齐，%d 条对不上（其中 %d 条会让生成目录里的工具跑不起来）"
              % (len(report["ok"]), len(report["aligned"]), len(report["bad"]), len(blockers)))
        if blockers:
            if endpoint_id:
                print("改法：这台机器该叫什么名字，写进 data/model_maps.json 的 endpoints.%s；"
                      "它压根没装的模型，改名也变不出来 —— 换机器或把文件传上去。"
                      % endpoint_id)
            else:
                print("改法：把 .env 里 SIMPLE_MODEL_MAP 对应的那一条改成 ComfyUI 认的名字"
                      "（子目录用 \\\\ 分隔，整行是 JSON），改完重启服务。")
    return 1 if blockers else 0


if __name__ == "__main__":
    sys.exit(main())
