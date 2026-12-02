# -*- coding: utf-8 -*-
"""缓存版本检查：静态资源的版本号只许有一个来源，源码里不许写死。

为什么改成这样
--------------
以前是「改 JS/CSS 时手动把 HTML 里的 ``?v=`` 加一」，于是同一份资源在十几个页面
里各写各的：有人写数字（``?v=19``）、有人写日期（``?v=2026.11.15.6``），漏一次就是
**新 HTML + 旧 JS**——旧脚本还在给新页面里已经删掉的节点 ``addEventListener``，初始化
抛 TypeError，按钮集体失灵（2026-11-15 的 AI 应用页，AGENTS 23）。那时这道脚本靠
比对 mtime 猜「有没有忘了升版」，本身也会误报（checkout / 空保存都会改 mtime）。

现在的契约（AGENTS 8.1）
------------------------
版本戳由服务端算：``static/`` 树里最新的 mtime，格式 ``YYYY.MM.DD.HHMM``，出口经
``app/asset_version.py`` 统一注入到每个 ``/static/...`` 引用上。所以源码里**不该出现
版本号**，出现就是第二份来源。

判据
----
1. ``static/*.html`` 里 ``/static/...?v=`` —— 报错（出口会补，写了反而会打架）
2. ``static/js/*.js`` 里 ``?v=<字面值>`` —— 报错（要用 ``window.__ASSET_V__``）
3. 静态资源引用指向不存在的文件 —— 报错

用法
----
    python scripts/cache_bust_check.py          # 只检查，有问题退出码 1
    python scripts/cache_bust_check.py --fix    # 把 HTML 里写死的 ?v= 抹掉
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"

# /static/...?v=xxx —— HTML 里一律不该出现
HTML_LITERAL = re.compile(r"(?P<path>/static/[^\"'\s<>()`]+?)\?v=(?P<ver>[^\"'\s<>&]*)")
# JS 里拼资源 URL：?v= 后面紧跟 ' 才是「拼接」，跟字面值就是写死
JS_LITERAL = re.compile(r"(?P<path>/static/(?:js|css)/[^\"'\s?]+)\?v=(?P<ver>[0-9A-Za-z.\-]+)")


def static_file(url_path: str) -> Path | None:
    """把 /static/js/x.js 映射到磁盘文件；跨出 static 的一律不认。"""
    rel = url_path.split("/static/", 1)[-1]
    target = (STATIC / rel).resolve()
    try:
        target.relative_to(STATIC.resolve())
    except ValueError:
        return None
    return target if target.is_file() else None


def scan() -> list[dict]:
    problems: list[dict] = []
    for page in sorted(STATIC.glob("*.html")):
        text = page.read_text(encoding="utf-8", errors="replace")
        for m in HTML_LITERAL.finditer(text):
            problems.append({"where": page.name, "path": m.group("path"),
                             "ver": m.group("ver"), "why": "literal-html",
                             "detail": "HTML 里写死了版本号，出口已统一注入"})
    for script in sorted((STATIC / "js").glob("*.js")):
        text = script.read_text(encoding="utf-8", errors="replace")
        for m in JS_LITERAL.finditer(text):
            problems.append({"where": f"js/{script.name}", "path": m.group("path"),
                             "ver": m.group("ver"), "why": "literal-js",
                             "detail": "JS 里写死了版本号，应读 window.__ASSET_V__"})
    for page in sorted(STATIC.glob("*.html")):
        text = page.read_text(encoding="utf-8", errors="replace")
        for m in re.finditer(r"/static/(?:js|css|images)/[^\"'\s<>()`?]+", text):
            if static_file(m.group(0)) is None:
                problems.append({"where": page.name, "path": m.group(0), "ver": "",
                                 "why": "missing", "detail": "引用的文件不存在"})
    return problems


def fix() -> int:
    """把 HTML 里写死的 ?v= 抹掉（出口会补上统一戳）。"""
    touched = 0
    for page in sorted(STATIC.glob("*.html")):
        text = page.read_text(encoding="utf-8")
        new = HTML_LITERAL.sub(lambda m: m.group("path"), text)
        if new != text:
            page.write_text(new, encoding="utf-8", newline="")
            touched += 1
            print(f"[fix] {page.name}")
    return touched


def main() -> int:
    ap = argparse.ArgumentParser(description="检查静态资源版本号是否只来自服务端注入")
    ap.add_argument("--fix", action="store_true", help="抹掉 HTML 里写死的 ?v=")
    ap.add_argument("--quiet", action="store_true", help="只在出错时输出")
    args = ap.parse_args()

    problems = scan()
    if args.fix and problems:
        if fix():
            problems = scan()

    if not problems:
        if not args.quiet:
            print("[ok] 版本号只有服务端一个来源，源码里没有写死的 ?v=")
        return 0

    for p in problems:
        label = {"literal-html": "写死在 HTML", "literal-js": "写死在 JS",
                 "missing": "缺文件"}[p["why"]]
        ver = f"?v={p['ver']}" if p["ver"] else ""
        print(f"[{label}] {p['where']}: {p['path']}{ver}  ({p['detail']})")
    print("\n版本戳由 app/asset_version.py 统一注入，源码里写死就是第二份来源。")
    print("HTML 里的多余版本：python scripts/cache_bust_check.py --fix")
    return 1


if __name__ == "__main__":
    sys.exit(main())
