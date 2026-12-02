# -*- coding: utf-8 -*-
"""探针：设置 → 关于 → 「Windows 安装包」这一块。

只验三件事（都是这次新加的，且都能一眼看出对错）：
  1. 区块出现，行里的版本 = 本机版本（说明读的是 /api/dist 而不是前端写死）；
  2. 「打开网盘」链接是网盘分享地址且带提取码；
  3. 把配置改成旧版本后，提示语变成「比本机旧」——证明 stale 判断真的在起作用。

第 3 步直接改 data/distribution.json 再读接口，不改前端任何代码；跑完恢复原文件。
"""
from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from cdp import Browser  # noqa: E402

sys.path.insert(0, str(ROOT))
from app import __version__  # noqa: E402

BASE = "http://127.0.0.1:3200"
CONF = ROOT / "data" / "distribution.json"
SHOT_DIR = ROOT / "data" / "tmp" / "dist-check"


def js_click(page, sel: str) -> None:
    page.eval("(function(){var e=document.querySelector(%s); if(e) e.click(); return !!e;})()"
              % json.dumps(sel))


def main() -> int:
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    backup = None
    if CONF.exists():
        backup = CONF.read_bytes()

    steps: list[tuple[str, bool, str]] = []
    with Browser.launch() as browser:
        page = browser.new_page()
        page.goto(BASE + "/h3")
        page.wait_for("!!window.__settingsModal", timeout=20)
        page.eval("window.__settingsModal.open('about')")
        page.wait_for("!!document.getElementById('smDist')", timeout=10)
        # 等接口回来（行里出现「最新版本」）
        page.wait_for("(document.getElementById('smDist')||{}).textContent.includes('最新版本')",
                      timeout=10)
        time.sleep(0.4)

        text = page.eval("document.getElementById('smDist').textContent") or ""
        hint = page.eval("(document.getElementById('smDistHint')||{}).textContent||''") or ""
        steps.append(("区块出现且读到配置", "最新版本" in text and "配置文件" in text, text[:120]))
        # 版本跟着代码走：写死过一次 v0.2.3，升版后这条就假失败了。
        steps.append((f"行里是 v{__version__} 且与本机一致",
                      f"v{__version__}" in text and "一致" in hint, hint))

        page.shot(str(SHOT_DIR / "about-dist.png"))

        # 链接挂在「打开网盘」按钮的 dataset 上（点开与这里是同一个值）。
        # 提取码从本机数据目录读，不写死在探针里（写死会把私人提取码带进源码）。
        local_cfg = ROOT / "data" / "distribution.json"
        try:
            code = json.loads(local_cfg.read_text(encoding="utf-8"))["windows"]["passcode"]
        except (OSError, ValueError, KeyError):
            code = ""
        steps.append(("链接带提取码", bool(code) and url.startswith("https://pan.quark.cn/")
                      and ("pwd=" + code) in url, url))

    # 第 3 步：把配置改成旧版本，提示语必须变
    if backup is not None:
        data = json.loads(backup.decode("utf-8"))
        data.setdefault("windows", {}).setdefault("latest", {})["version"] = "0.2.2"
        CONF.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            with Browser.launch() as browser:
                page = browser.new_page()
                page.goto(BASE + "/h3")
                page.wait_for("!!window.__settingsModal", timeout=20)
                page.eval("window.__settingsModal.open('about')")
                page.wait_for("(document.getElementById('smDistHint')||{}).textContent"
                              ".includes('比本机')", timeout=12)
                hint2 = page.eval("(document.getElementById('smDistHint')||{}).textContent||''") or ""
                steps.append(("配置变旧后提示「比本机旧」", "比本机" in hint2, hint2))
                page.shot(str(SHOT_DIR / "about-dist-stale.png"))
        finally:
            CONF.write_bytes(backup)

    ok = all(s[1] for s in steps)
    for name, passed, detail in steps:
        print(("PASS " if passed else "FAIL ") + name + "  |  " + str(detail)[:160].replace("\n", " "))
    print("截图：", SHOT_DIR)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
