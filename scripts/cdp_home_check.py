# -*- coding: utf-8 -*-
"""探针：设置 → 关于 → 「数据目录」这一行。

验四件事：
  1. 显示的是**数据根**（`/api/status` 的 `home_dir`），不是 data 子目录 ——
     用户要搬的是整个家，指到 `.../data` 会只搬一半；
  2. 网页版没有「更改」按钮（`SIMPLE_HOME` 由启动命令决定，页面上点了也没意义）；
  3. 桌面版（注入一个假 bridge 模拟）才出现按钮与说明；
  4. 点了按钮、用户取消选目录时不能报错、不能把按钮卡在「复制中…」。

第 3 步为什么用假 bridge：真实桌面壳不能在 CDP 里跑起来（它是另一个进程）。
这里只验**渲染分支**与优雅降级，真正的搬迁由 `tests/test_core.py` 的
`HomeMoveTests` 覆盖（它会在临时目录里真的复制一遍并校验 SQLite 快照）。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from cdp import Browser  # noqa: E402

BASE = "http://127.0.0.1:3200"
SHOT_DIR = ROOT / "data" / "tmp" / "home-check"


def main() -> int:
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    steps: list[tuple[str, bool, str]] = []

    with Browser.launch() as browser:
        page = browser.new_page()
        page.goto(BASE + "/h3")
        page.wait_for("!!window.__settingsModal", timeout=20)
        page.eval("window.__settingsModal.open('about')")
        page.wait_for("!!document.getElementById('smAbout')", timeout=10)
        # 等 /api/status 回来（行里出现「静态版本戳」）
        page.wait_for("(document.getElementById('smAbout')||{}).textContent"
                      ".indexOf('静态版本戳')>=0", timeout=12)
        time.sleep(0.4)

        home = page.eval("fetch('/api/status').then(r=>r.json()).then(d=>d.home_dir||'')") or ""
        text = page.eval("document.getElementById('smAbout').textContent") or ""
        steps.append(("数据目录行存在", "数据目录" in text, text[:140]))
        steps.append(("显示的是数据根而不是 data/ 子目录",
                      bool(home) and home in text, f"home_dir={home}"))

        has_btn = page.eval("!!document.getElementById('smHomeBtn')")
        hint_hidden = page.eval("(document.getElementById('smHomeHint')||{}).hidden")
        steps.append(("网页版不显示「更改」按钮", has_btn is False, f"hasBtn={has_btn}"))
        steps.append(("网页版说明也隐藏", hint_hidden is True, f"hidden={hint_hidden}"))

        # 假装自己是桌面版：bridge 只提供页面会用到的那几个方法
        # （info 供「更新」区块读版本，pickFiles 返回空数组 = 用户取消）。
        page.eval(
            "(function(){window.__TINGYIN_CANVAS_DESKTOP__={"
            "info:function(){return Promise.resolve({version:'0.0.0',"
            "dataRoot:'',dataRootSource:'probe'});},"
            "pickFiles:function(){return Promise.resolve([]);},"
            "setHome:function(){return Promise.resolve({});},"
            "restart:function(){return Promise.resolve();}};"
            "window.__settingsModal.refresh();return true;})()"
        )
        page.wait_for("!!document.getElementById('smHomeBtn')", timeout=10)
        time.sleep(0.3)
        hint = page.eval("(document.getElementById('smHomeHint')||{}).textContent||''") or ""
        steps.append(("桌面模式下出现「更改」", True, "ok"))
        steps.append(("说明写明「复制 / 旧目录保留」",
                      "复制" in hint and "旧目录保留" in hint, hint[:120]))
        page.shot(str(SHOT_DIR / "about-home.png"))

        # 点一下：假 bridge 返回 []（取消）→ 不应改按钮文案、不应抛错
        before = page.eval("(document.getElementById('smHomeBtn')||{}).textContent||''") or ""
        page.eval("(function(){var b=document.getElementById('smHomeBtn'); if(b) b.click(); return !!b;})()")
        time.sleep(0.8)
        after = page.eval("(document.getElementById('smHomeBtn')||{}).textContent||''") or ""
        steps.append(("取消选目录后按钮恢复正常", before == "更改" and after == "更改",
                      f"before={before!r} after={after!r}"))

    ok = all(s[1] for s in steps)
    for name, passed, detail in steps:
        print(("PASS " if passed else "FAIL ") + name + "  |  " + str(detail)[:160].replace("\n", " "))
    print("截图：", SHOT_DIR)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
