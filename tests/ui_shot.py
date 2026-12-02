"""兼容入口：实现只保留一份，放在 skill 里。

    .codebuddy/skills/ui-visual-verify/scripts/ui_shot.py

保留这个文件是因为旧文档、旧命令都写的是 `tests/ui_shot.py`，换路径会断。
新增用法见 skill 的 SKILL.md，核心是先让 UI_SHOT_PY 指向装了 playwright 的解释器：

    set UI_SHOT_PY=C:\\path\\to\\venv\\Scripts\\python.exe
    "%UI_SHOT_PY%" tests\\ui_shot.py --url http://127.0.0.1:3200/param-panel --check ^
        --out "%LOCALAPPDATA%\\libtvs-shots\\a.png"

没有装 playwright 的解释器就不必走这条：`scripts/cdp_shot.py` 只用标准库直连 CDP，
判据同一套（同一个 probe_layout.js），见 SKILL.md「无依赖路径」。
"""
from __future__ import annotations

import runpy
from pathlib import Path

TARGET = (Path(__file__).resolve().parents[1]
          / ".codebuddy" / "skills" / "ui-visual-verify" / "scripts" / "ui_shot.py")

if not TARGET.is_file():
    raise SystemExit("找不到实现：" + str(TARGET))

# run_path 会把 __file__ 设成目标路径，脚本里的 HERE 仍然指向 skill 的 scripts 目录，
# 同目录的 probe_layout.js / probe_svg.js 照常可用。
runpy.run_path(str(TARGET), run_name="__main__")
