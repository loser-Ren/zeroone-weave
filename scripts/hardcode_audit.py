# -*- coding: utf-8 -*-
"""硬编码审计：把项目里「本该是数据、却写成了代码」的东西列出来。

为什么需要它
------------
「加一个模型/模板/档位要改前端」这类问题不会自己消失，也不会被普通单测发现 ——
它只在某个人第二次抄同一份清单时出现。这个脚本把可疑点按类别列成清单，并提供
`--check` 模式当门禁：新增一处硬编码会让检查失败，修掉一处不会（基线按「不超过」
比对）。已经确认「就该写在代码里」的地方，用行内注释标记：

    const ICON = {...};   // hardcode-ok: 图标路径是渲染细节，不是配置

类别（都是「数据」而不是「代码」）
----------------------------------
  workflow   工作流文件名字面量（换模板要改代码）
  node_id    `'136': {...}` 这种节点号落表（模板改了节点号就静默失效）
  model_list 模型/工具/档位清单（加一条要改代码）
  endpoint   写死的本地地址、端口、绝对路径（换机器/换端口就坏）
  port       服务端口字面量

用法
----
    python scripts/hardcode_audit.py              # 打印清单
    python scripts/hardcode_audit.py --json       # 机器可读
    python scripts/hardcode_audit.py --check      # 门禁：新增即失败
    python scripts/hardcode_audit.py --write-baseline
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "scripts" / "hardcode_baseline.json"
SCAN_DIRS = ["app", "static/js", "scripts"]
SCAN_FILES = ["run.py"]
SKIP_PARTS = ("node_modules", ".venv", "assets", "__pycache__")

OK_MARK = "hardcode-ok"
# 整份文件就是数据层（目录 / 档位表 / 内核绑定表）：这里的「硬编码」是设计，
# 不是遗漏。标了这个字符串的文件不参与审计 —— 但别拿它当万能豁免，
# 数据层之外的代码仍然要按类别逐条看。
DATA_LAYER_MARK = "hardcode-audit: data-layer"
# 界面形态文件（主题、按钮档、导航项）：清单是渲染细节，不是业务模型。
# 这两类标记之外的代码一律按类别审 —— 标记本身也是要 review 的东西。
UI_FORM_MARK = "hardcode-audit: ui-form"

WORKFLOW_RE = re.compile(r"""['"](?:canvas|workflows)/[\w\u4e00-\u9fff.\-]+\.json['"]""")
NODE_ID_RE = re.compile(r"""['"](\d{2,4})['"]\s*:\s*\{""")
MODEL_LIST_RE = re.compile(r"""(?:const|let|var)\s+([A-Z][A-Z0-9_]{2,})\s*=\s*\[""")
PY_TABLE_RE = re.compile(r"^([A-Z][A-Z0-9_]{3,})\s*(?::\s*[^=]+)?=\s*[\[{]", re.M)
OBJECT_ENTRY_RE = re.compile(r"\{\s*[A-Za-z_'\"\u4e00-\u9fff]+")
ENDPOINT_RE = re.compile(r"""(?:127\.0\.0\.1|localhost)(?::\d{2,5})?|[A-Za-z]:\\\\|/Users/|/home/""")


def _walk() -> list[Path]:
    files: list[Path] = []
    for folder in SCAN_DIRS:
        base = ROOT / folder
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if not path.is_file() or path.suffix not in (".py", ".js"):
                continue
            if any(part in SKIP_PARTS for part in path.parts):
                continue
            files.append(path)
    for name in SCAN_FILES:
        path = ROOT / name
        if path.is_file():
            files.append(path)
    return sorted(files)


def _marked(line: str, context: list[str]) -> bool:
    """行内或上一行标了 hardcode-ok 就放过（带理由的例外，比默默豁免好）。"""
    return OK_MARK in line or (context and OK_MARK in context[-1])


def _block_has_objects(lines: list[str], start: int, limit: int = 40) -> int:
    """从 `const X = [` 往后数对象条目，返回条数（用来区分清单和普通数组）。"""
    count = 0
    depth = 0
    for line in lines[start:start + limit]:
        depth += line.count("[") - line.count("]")
        if OBJECT_ENTRY_RE.search(line):
            count += 1
        if depth <= 0 and ("]" in line):
            break
    return count


def _py_table_is_tools(lines: list[str], start: int, limit: int = 120) -> bool:
    """Python 表里出现 workflow/label 这类字段，说明它是「模型/工具清单」而不是常量映射。"""
    body = "\n".join(lines[start:start + limit])
    return bool(re.search(r"""[\"'](?:workflow|label|modes|aliases)[\"']\s*:""", body))


def scan() -> list[dict]:
    hits: list[dict] = []
    for path in _walk():
        rel = str(path.relative_to(ROOT)).replace("\\", "/")
        text = path.read_text(encoding="utf-8", errors="replace")
        head = "\n".join(text.splitlines()[:30])
        if DATA_LAYER_MARK in head or UI_FORM_MARK in head:
            continue
        lines = text.splitlines()
        is_js = path.suffix == ".js"
        for no, line in enumerate(lines, 1):
            stripped = line.strip()
            if stripped.startswith(("//", "*", "/*", "#")) and OK_MARK not in line:
                continue      # 注释里提到模板名/节点号不算硬编码
            context = lines[max(0, no - 2):no - 1]
            if _marked(line, context):
                continue
            if WORKFLOW_RE.search(line):
                hits.append({"rule": "workflow", "file": rel, "line": no,
                             "text": stripped[:160]})
                continue
            if is_js and NODE_ID_RE.search(line):
                hits.append({"rule": "node_id", "file": rel, "line": no,
                             "text": stripped[:160]})
                continue
            if is_js:
                hit = MODEL_LIST_RE.search(line)
                if hit and _block_has_objects(lines, no - 1) >= 2:
                    hits.append({"rule": "model_list", "file": rel, "line": no,
                                 "text": f"{hit.group(1)} = [...]（{stripped[:80]}）"})
                    continue
            else:
                hit = PY_TABLE_RE.search(line)
                if hit and line.rstrip().endswith(("[", "{")) and _py_table_is_tools(lines, no - 1):
                    hits.append({"rule": "py_table", "file": rel, "line": no,
                                 "text": f"{hit.group(1)}（{stripped[:80]}）"})
                    continue
            if is_js and ENDPOINT_RE.search(line) and "location.origin" not in line \
                    and not stripped.startswith(("import", "from")):
                hits.append({"rule": "endpoint", "file": rel, "line": no,
                             "text": stripped[:160]})
    return hits


def _counts(hits: list[dict]) -> dict:
    out: dict[str, int] = {}
    for hit in hits:
        key = f"{hit['file']}::{hit['rule']}"
        out[key] = out.get(key, 0) + 1
    return out


def report(hits: list[dict]) -> None:
    if not hits:
        print("没有发现数据类硬编码。")
        return
    by_rule: dict[str, list[dict]] = {}
    for hit in hits:
        by_rule.setdefault(hit["rule"], []).append(hit)
    for rule in sorted(by_rule):
        rows = by_rule[rule]
        print(f"\n== {rule}（{len(rows)}）")
        for hit in rows[:30]:
            print(f"  {hit['file']}:{hit['line']}  {hit['text']}")
        if len(rows) > 30:
            print(f"  …… 还有 {len(rows) - 30} 处")
    print(f"\n合计 {len(hits)} 处；确认该留在代码里的，行内标 `{OK_MARK}: 理由`。")


def check(hits: list[dict]) -> int:
    if not BASELINE.is_file():
        print(f"缺少基线文件 {BASELINE.name}，先跑 --write-baseline。")
        return 2
    base = json.loads(BASELINE.read_text(encoding="utf-8"))
    known: dict = base.get("counts") or {}
    now = _counts(hits)
    worse = {key: (known.get(key, 0), value) for key, value in now.items()
             if value > known.get(key, 0)}
    better = {key: (known.get(key, 0), value) for key, value in known.items()
              if now.get(key, 0) < value}
    if better:
        print("已经修掉的（把基线调低，别让门禁虚高）：")
        for key, (was, now_v) in sorted(better.items()):
            print(f"  {key}: {was} → {now_v}")
    if worse:
        print("新增的数据类硬编码：")
        for key, (was, now_v) in sorted(worse.items()):
            print(f"  {key}: {was} → {now_v}")
            for hit in _counts_map(hits, key)[:5]:
                print(f"    {hit['file']}:{hit['line']}  {hit['text']}")
        return 1
    print("硬编码没有增加。")
    return 0


def _counts_map(hits: list[dict], key: str) -> list[dict]:
    return [hit for hit in hits if f"{hit['file']}::{hit['rule']}" == key]


def write_baseline(hits: list[dict]) -> int:
    payload = {"note": "硬编码基线：数字是「允许存在的处数」，只减不增。", "counts": _counts(hits)}
    BASELINE.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已写入 {BASELINE.relative_to(ROOT)}（{sum(payload['counts'].values())} 处）")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="数据类硬编码审计")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--check", action="store_true", help="门禁模式：新增即失败")
    parser.add_argument("--write-baseline", action="store_true", help="重写基线")
    args = parser.parse_args()
    hits = scan()
    if args.json:
        print(json.dumps(hits, ensure_ascii=False, indent=1))
        return 0
    if args.write_baseline:
        return write_baseline(hits)
    if args.check:
        return check(hits)
    report(hits)
    return 0


if __name__ == "__main__":
    sys.exit(main())
